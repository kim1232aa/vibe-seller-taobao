import type { ReactElement } from 'react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import { MainImageWorkbench } from '../views/MainImageWorkbench'
import { makeStore } from '../test/factories'
import { main34Api } from '../api'

const testI18n = i18n.createInstance()
testI18n.use(initReactI18next).init({
  resources: { zh: { translation: zhTranslation } },
  lng: 'zh',
  fallbackLng: 'zh',
  interpolation: { escapeValue: false },
})

function wrap(ui: ReactElement) {
  return <I18nextProvider i18n={testI18n}>{ui}</I18nextProvider>
}

describe('MainImageWorkbench HD size hints', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('displays live-verified 1440x1920 / 1440x1440 output target and 750x1000 min floor in toolbar hint', async () => {
    const store = makeStore({ id: 'tb-hint', name: 'TB Hint', platforms: ['taobao'] })
    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-hint',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: {},
      items: [],
    })
    render(wrap(<MainImageWorkbench store={store} />))
    expect(
      await screen.findByText(/3:4 主图推荐 1440×1920（最低 750×1000），1:1 主图推荐 1440×1440（最低 750×750），≤ 20 MB/),
    ).toBeInTheDocument()
  })
})
