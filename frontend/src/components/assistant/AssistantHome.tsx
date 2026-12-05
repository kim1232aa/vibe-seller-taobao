import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { MobileMenuButton } from '../MobileMenuButton'
import { ShellIcon } from './ShellIcon'

export function AssistantHome({ storeName, mobile, openNav, children }: {
  storeName?: string; mobile: boolean; openNav: () => void; children: ReactNode
}) {
  const { t } = useTranslation()
  return <main className="assistant-home" aria-label={t('storeAssistant.title')}>
    <header className="assistant-topbar">
      {mobile && <MobileMenuButton label={t('common.menu')} onClick={openNav} />}
      <ShellIcon name="store" size={17} /><span className="truncate">{storeName || t('storeAssistant.crossStore')}</span>
      <span className="text-gray-300" aria-hidden="true">/</span><span>{t('storeAssistant.newChat')}</span>
    </header>
    <div className="assistant-welcome"><div className="assistant-mark" aria-hidden="true"><ShellIcon name="store" size={30} /></div>
      <h1>{t('storeAssistant.welcome')}</h1>
      <p>{storeName ? t('storeAssistant.currentStore', { name: storeName }) : t('storeAssistant.crossHint')}</p>
    </div>
    <div className="assistant-dock">{children}</div>
  </main>
}
