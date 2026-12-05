import { useRouter, useRouterState } from '@tanstack/react-router'

function isDrawerEntry(state: object) {
  return 'vsDrawer' in state && state.vsDrawer === true
}

export function useMobileBackStack(isMobile: boolean) {
  const router = useRouter()
  const drawerEntry = useRouterState({ select: s => isDrawerEntry(s.location.state) })

  function setNavOpen(open: boolean) {
    if (!isMobile) return
    const { href, state } = router.history.location
    if (open === isDrawerEntry(state)) return
    if (open) router.history.push(href, { ...state, vsDrawer: true })
    else router.history.back()
  }

  return [isMobile && drawerEntry, setNavOpen] as const
}
