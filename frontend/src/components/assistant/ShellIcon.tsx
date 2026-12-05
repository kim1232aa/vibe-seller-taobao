const paths = {
  chat: 'M20 12a8 8 0 0 1-8 8H5l-3 2 1.4-5A8 8 0 1 1 20 12Z',
  compose: 'M13 5H6a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-7M17 3l4 4-9 9-5 1 1-5 9-9Z',
  search: 'M16 16l5 5M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0Z',
  store: 'M3 10l2-6h14l2 6M3 10a3 3 0 0 0 5 2 3 3 0 0 0 5 0 3 3 0 0 0 5 0 2.5 2.5 0 0 0 3-2M5 14v6h14v-6M9 20v-5h5v5',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 6v6l4 2',
  grid: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  image: 'M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Zm-2 13 5-5 4 4 3-3 6 6M15.5 8h.02',
  book: 'M12 5C8 3 5 3 2 4v15c3-1 6-1 10 1 4-2 7-2 10-1V4c-3-1-6-1-10 1v15',
  send: 'M12 19V5m-7 7 7-7 7 7',
  attach: 'm8 13 6-6a2.2 2.2 0 0 1 3 3l-8 8a4 4 0 0 1-6-6l9-9a5.7 5.7 0 1 1 8 8l-9 9',
  down: 'm7 10 5 5 5-5',
  plus: 'M12 5v14M5 12h14',
  panel: 'M4 4h16a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1Zm5 0v16',
}

export function ShellIcon({ name, size = 18 }: { name: keyof typeof paths; size?: number }) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" className="shrink-0"><path d={paths[name]} /></svg>
}
