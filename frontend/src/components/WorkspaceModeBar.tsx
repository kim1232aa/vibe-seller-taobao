import { useTranslation } from 'react-i18next'
import { MobileMenuButton } from './MobileMenuButton'

export function WorkspaceModeBar({ assistant, select, mobile, openNav }: {
  assistant: boolean
  select: (active: boolean) => void
  mobile: boolean
  openNav: () => void
}) {
  const { t } = useTranslation()
  return (
    <div className="px-4 py-2.5 bg-white border-b border-gray-100 flex items-center justify-end gap-2">
      {mobile && <MobileMenuButton onClick={openNav} label={t('common.menu', 'Menu')} className="mr-auto -ml-1" />}
      <div className="inline-flex rounded-lg border border-gray-200 p-1 gap-1">
        {(['modeFiles', 'modeAI'] as const).map(mode => {
          const active = (mode === 'modeAI') === assistant
          return <button key={mode} type="button" aria-pressed={active} onClick={() => select(mode === 'modeAI')}
            className={`px-4 py-1.5 rounded-md transition-colors flex flex-col items-center ${active ? 'bg-gray-100 text-gray-800' : 'text-gray-400 hover:text-gray-600 hover:bg-gray-50'}`}>
            <span className="text-sm font-medium">{t(`workspace.${mode}`)}</span>
            <span className="text-[10px] opacity-60">{t(`workspace.${mode}Sub`)}</span>
          </button>
        })}
      </div>
    </div>
  )
}
