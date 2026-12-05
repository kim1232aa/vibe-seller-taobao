import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import i18n from 'i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import { StoreForm } from '../components/StoreForm'
import type { Store } from '../types'

const i18nZh = i18n.createInstance()
void i18nZh.use(initReactI18next).init({
  lng: 'zh',
  resources: { zh: { translation: zhTranslation } },
  interpolation: { escapeValue: false },
})

const amazonStore: Store = {
  id: 'store-demo-1',
  name: '示例新店',
  browser_backend: 'chrome',
  browser_config: {},
  ziniao_account_id: null,
  browser_oauth: null,
  platforms: ['amazon'],
  countries: ['US'],
  platform_countries: { amazon: ['US'] },
  external_cdp_port: null,
  external_cdp_meta: null,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

describe('StoreForm platform switching', () => {
  it('prunes unchecked platforms from platform_countries when switching Amazon to Taobao', () => {
    const onSubmit = vi.fn()
    render(
      <I18nextProvider i18n={i18nZh}>
        <StoreForm
          mode="edit"
          initialValues={amazonStore}
          onSubmit={onSubmit}
          onCancel={vi.fn()}
        />
      </I18nextProvider>,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Amazon' }))
    fireEvent.click(screen.getByRole('button', { name: '淘宝' }))
    fireEvent.click(screen.getByRole('button', { name: '保存' }))

    expect(onSubmit).toHaveBeenCalledTimes(1)
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      platforms: ['taobao'],
      countries: ['CN'],
      platform_countries: { taobao: ['CN'] },
    })
  })

  it('can add a Pinduoduo CN shop without changing an existing overseas market', () => {
    const save = vi.fn()
    render(<I18nextProvider i18n={i18nZh}><StoreForm mode="edit" initialValues={{ ...amazonStore, countries: ['JP'], platform_countries: { amazon: ['JP'] } }} onSubmit={save} onCancel={() => {}} /></I18nextProvider>)
    fireEvent.click(screen.getByRole('button', { name: '拼多多' }))
    expect(screen.getByRole('button', { name: '拼多多', pressed: true })).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    expect(save.mock.calls[0][0]).toMatchObject({ platforms: ['amazon', 'pdd'], countries: ['JP', 'CN'], platform_countries: { amazon: ['JP'], pdd: ['CN'] } })
  })

  it('defaults new stores to taobao while keeping amazon and noon selectable', () => {
    const onSubmit = vi.fn()
    render(
      <I18nextProvider i18n={i18nZh}>
        <StoreForm
          mode="create"
          onSubmit={onSubmit}
          onCancel={vi.fn()}
        />
      </I18nextProvider>,
    )

    expect(screen.getByRole('button', { name: 'Amazon' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'noon' })).toBeInTheDocument()
    fireEvent.change(screen.getByPlaceholderText('店铺名称...'), {
      target: { value: '新建淘宝店' },
    })
    fireEvent.click(screen.getByRole('button', { name: '创建' }))

    expect(onSubmit).toHaveBeenCalledTimes(1)
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      platforms: ['taobao'],
      countries: ['CN'],
      platform_countries: { taobao: ['CN'] },
    })
  })
})
