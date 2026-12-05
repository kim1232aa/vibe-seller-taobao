import { useState } from 'react'
import type { Store } from '../../types'
import { checkTaobaoOrTmall } from '../mainImageWorkbenchGuide/guideHelpers'
import { BenchmarkComparePanel } from './BenchmarkComparePanel'
import { CompetitorWatchPanel } from './CompetitorWatchPanel'

export function PeersWorkbench({ stores, storeId, canTakeOver = true }: { stores: Store[]; storeId: string | null; canTakeOver?: boolean }) {
  const [publicWatch, setPublicWatch] = useState(false)
  const selected = stores.find(store => store.id === storeId)
  const showPublic = !storeId || checkTaobaoOrTmall(selected ?? null)
  const watching = showPublic && publicWatch
  return <div className="space-y-3 p-4 text-sm">
    {showPublic && <div role="group" aria-label="同行工具" className="flex flex-wrap gap-2">
      <button type="button" className="rounded border border-gray-300 px-2 py-1 aria-pressed:bg-slate-800 aria-pressed:text-white" aria-pressed={!watching} onClick={() => setPublicWatch(false)}>经营对标</button>
      <button type="button" className="rounded border border-gray-300 px-2 py-1 aria-pressed:bg-slate-800 aria-pressed:text-white" aria-pressed={watching} onClick={() => setPublicWatch(true)}>同行店铺公开监控</button>
    </div>}
    {watching ? <CompetitorWatchPanel storeId={storeId} canTakeOver={canTakeOver} /> : <BenchmarkComparePanel stores={stores} storeId={storeId} />}
  </div>
}
