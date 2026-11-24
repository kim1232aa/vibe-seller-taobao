import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import i18n from 'i18next'
import enTranslation from '../i18n/locales/en/translation.json'
import zhTranslation from '../i18n/locales/zh/translation.json'
import { StoreForm } from '../components/StoreForm'
import { api } from '../api'
import type { Store } from '../types'

vi.mock('../api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    del: vi.fn(),
  },
}))

const i18nZh = i18n.createInstance()
i18nZh.use(initReactI18next).init({
  resources: { zh: { translation: zhTranslation } },
  lng: 'zh',
  fallbackLng: 'zh',
  interpolation: { escapeValue: false },
})

const taobaoStore: Partial<Store> = {
  id: 'store-tb-1',
  name: 'Acme Taobao',
  browser_backend: 'chrome',
  browser_config: {},
  platforms: ['taobao'],
  countries: ['CN'],
  platform_countries: { taobao: ['CN'] },
  external_cdp_port: null,
  external_cdp_meta: null,
}

describe('StoreForm external browser CDP section', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('has matching EN and ZH translation keys for stores.externalBrowser', () => {
    const enKeys = Object.keys(enTranslation.stores.externalBrowser).sort()
    const zhKeys = Object.keys(zhTranslation.stores.externalBrowser).sort()
    expect(enKeys).toEqual(zhKeys)
  })

  it('hides external browser section for non-Taobao stores', () => {
    render(
      <I18nextProvider i18n={i18nZh}>
        <StoreForm
          mode="edit"
          initialValues={{
            ...taobaoStore,
            platforms: ['amazon'],
            platform_countries: { amazon: ['US'] },
          }}
          onSubmit={vi.fn()}
          onCancel={vi.fn()}
        />
      </I18nextProvider>
    )
    expect(screen.queryByText('接入已打开的浏览器（调试端口）')).toBeNull()
  })

  it('probes, binds with unconfirmed ownership badge, and unbinds', async () => {
    const onChanged = vi.fn()
    const probePayload = {
      port: 9222,
      host: '127.0.0.1',
      alive: true,
      is_cdp_browser: true,
      status: 'ready',
      browser: 'Chrome/136.0.7103.93',
      protocol_version: '1.3',
      ws_url_valid: true,
      total_pages: 1,
      taobao_pages: [
        {
          title: '千牛素材中心',
          url: 'https://myseller.taobao.com/home.htm/SellManage/all_sucai',
          is_seller_page: true,
          is_login_wall: false,
        },
      ],
      has_qianniu_page: true,
      login_wall_detected: false,
      ownership: 'unknown',
      ownership_detail: {
        ownership: 'unknown',
        pid: null,
        user_data_dir: null,
        listen_address: '127.0.0.1',
        remote_allow_origins_warning: false,
        checked_at: '2026-11-24T00:00:00+00:00',
      },
      error: null,
    }
    vi.mocked(api.post).mockResolvedValueOnce(probePayload)
    vi.mocked(api.put).mockResolvedValueOnce({
      store_id: 'store-tb-1',
      external_cdp_port: 9222,
      host: '127.0.0.1',
      ownership: 'unknown',
      meta: {
        pid: null,
        user_data_dir: null,
        bound_at: '2026-11-24T00:00:00+00:00',
        ownership: 'unknown',
      },
      active_session_source: 'external',
      shadowed_by_managed: false,
      probe: probePayload,
    })
    vi.mocked(api.del).mockResolvedValueOnce({
      ok: true,
      store_id: 'store-tb-1',
      external_cdp_port: null,
      message: '外部浏览器，请手动关闭',
    })

    render(
      <I18nextProvider i18n={i18nZh}>
        <StoreForm
          mode="edit"
          initialValues={taobaoStore}
          onSubmit={vi.fn()}
          onCancel={vi.fn()}
          onExternalBrowserChanged={onChanged}
        />
      </I18nextProvider>
    )

    const input = screen.getByLabelText('接入已打开的浏览器（调试端口）')
    fireEvent.change(input, { target: { value: '9222' } })
    fireEvent.click(screen.getByRole('button', { name: '测试连接' }))

    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        '/api/stores/store-tb-1/external-browser/probe',
        { cdp_port: 9222 }
      )
    })
    expect(await screen.findByText(/Chrome\/136\.0\.7103\.93/)).toBeTruthy()
    expect(screen.getByText('千牛素材中心')).toBeTruthy()
    expect(screen.getAllByText('未确认归属').length).toBeGreaterThan(0)

    fireEvent.click(screen.getByRole('button', { name: '绑定端口' }))
    await waitFor(() => {
      expect(api.put).toHaveBeenCalledWith(
        '/api/stores/store-tb-1/external-browser',
        { cdp_port: 9222 }
      )
    })
    expect(onChanged).toHaveBeenCalledTimes(1)
    expect(await screen.findByText('已绑定 127.0.0.1:9222')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: '解除绑定' }))
    await waitFor(() => {
      expect(api.del).toHaveBeenCalledWith('/api/stores/store-tb-1/external-browser')
    })
    expect(await screen.findByText('外部浏览器，请手动关闭')).toBeTruthy()
    expect(onChanged).toHaveBeenCalledTimes(2)
  })

  it('shows non-loopback LAN exposure warning when probe flags non_loopback_warning', async () => {
    vi.mocked(api.post).mockResolvedValueOnce({
      port: 9222,
      host: '127.0.0.1',
      alive: false,
      is_cdp_browser: false,
      status: 'unsafe_endpoint',
      browser: null,
      protocol_version: null,
      ws_url_valid: false,
      total_pages: 0,
      taobao_pages: [],
      has_qianniu_page: false,
      login_wall_detected: false,
      ownership: 'other',
      ownership_detail: {
        ownership: 'other',
        pid: 4242,
        user_data_dir: '/tmp/ext',
        listen_address: '0.0.0.0',
        non_loopback_warning: true,
        remote_allow_origins_warning: false,
        checked_at: '2026-11-24T00:00:00+00:00',
      },
      error: "Port 9222 listens on non-loopback address '0.0.0.0'",
    })

    render(
      <I18nextProvider i18n={i18nZh}>
        <StoreForm
          mode="edit"
          initialValues={taobaoStore}
          onSubmit={vi.fn()}
          onCancel={vi.fn()}
        />
      </I18nextProvider>
    )

    const input = screen.getByLabelText('接入已打开的浏览器（调试端口）')
    fireEvent.change(input, { target: { value: '9222' } })
    fireEvent.click(screen.getByRole('button', { name: '测试连接' }))

    expect(
      await screen.findByText(/该端口监听在非回环地址/)
    ).toBeTruthy()
  })
})
