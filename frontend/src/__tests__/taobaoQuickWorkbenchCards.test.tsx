import { render, screen, fireEvent, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import '../i18n'
import { api } from '../api'
import { TaobaoQuickActions } from '../components/tasks/TaobaoQuickActions'
import { useTasksViewNavigation } from '../components/mainImageWorkbenchGuide/guideHelpers'
import { makeStore } from '../test/factories'

const store = makeStore({ id: 'example-store', platforms: ['taobao'] })

function HubWithNavigation() {
  const nav = useTasksViewNavigation({ selectedStore: store, taskSubTab: 'onetime', setTaskSubTab: vi.fn(), setSelectedTask: vi.fn(), setSelectedSchedule: vi.fn() })
  if (nav.isBuyerShowTab) return <h1>买家秀已选中</h1>
  if (nav.isVideoStudioTab) return <h1>主图视频已选中</h1>
  return (
    <TaobaoQuickActions
      store={store} onOpenMainImage={nav.onSelectMainImage} onOpenCollect={nav.onSelectCollect}
      onOpenMaterialCenter={nav.onSelectMaterialCenter} onStartSkillTask={vi.fn()}
      onOpenBuyerShow={nav.onSelectBuyerShow} onOpenVideoStudio={nav.onSelectVideoStudio}
    />
  )
}

afterEach(() => vi.restoreAllMocks())

it.each(['买家秀', '主图视频'])('the %s quick card selects its own workbench through the existing navigation', async title => {
  vi.spyOn(api, 'get').mockResolvedValue({ supported: false })
  render(<HubWithNavigation />)
  const hub = within(screen.getByTestId('taobao-quick-hub'))
  fireEvent.click(hub.getByRole('button', { name: new RegExp(`${title}工作台`) }))
  expect(await screen.findByRole('heading', { name: `${title}已选中` })).toBeInTheDocument()
})

it('自动填充登录 button calls the explicit endpoint once and renders the Chinese result', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ supported: false })
  const post = vi.spyOn(api, 'post').mockResolvedValueOnce({
    status: 'needs_human_verification',
    filled: true,
    logged_in: false,
    needsUser: true,
    reason: '检测到滑块验证，自动拖拽已关闭 —— 请在弹出的窗口里手动完成验证',
    fields: { username: 'seller-account', submitted: true },
  })
  render(<HubWithNavigation />)
  const hub = within(screen.getByTestId('taobao-quick-hub'))
  fireEvent.click(hub.getByTestId('quick-autofill-login-btn'))
  expect(await screen.findByTestId('autofill-login-result')).toHaveTextContent('检测到滑块验证')
  expect(screen.getByTestId('autofill-login-result')).toHaveTextContent('手动完成验证')
  expect(post).toHaveBeenCalledTimes(1)
  expect(post).toHaveBeenCalledWith('/api/stores/example-store/autofill-login', {})
})

it('自动填充登录 failure detail from a 409 is shown as-is', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ supported: false })
  vi.spyOn(api, 'post').mockRejectedValueOnce(
    Object.assign(new Error('Request failed (409)'), {
      status: 409,
      detail: '该店铺已在代填中，请等这一轮结束再试',
    }),
  )
  render(<HubWithNavigation />)
  const hub = within(screen.getByTestId('taobao-quick-hub'))
  fireEvent.click(hub.getByTestId('quick-autofill-login-btn'))
  expect(await screen.findByTestId('autofill-login-result')).toHaveTextContent('该店铺已在代填中')
})
