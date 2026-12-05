import { api } from '../../api'
import type { CandidateOut, Main34Item } from '../../types'

type SlotLibraryItem = Pick<Main34Item, 'store_id' | 'item_id'>

interface SlotLibraryImage {
  id: string
  title: string
  name: string
  source: 'main34' | 'material'
  item_id: string
  width: number
  height: number
  size_bytes: number
  thumbnail_url: string
}

interface SlotLibraryPage {
  items: SlotLibraryImage[]
  total: number
  offset: number
  limit: number
}

function base({ store_id, item_id }: SlotLibraryItem): string {
  return `/api/stores/${encodeURIComponent(store_id)}/main-3-4/items/${encodeURIComponent(item_id)}`
}

export const slotLibraryApi = {
  list: (item: SlotLibraryItem, offset: number, signal: AbortSignal): Promise<SlotLibraryPage> =>
    api.get(`${base(item)}/library?offset=${offset}`, { signal }),
  useImage: (item: SlotLibraryItem, slotIndex: number, imageId: string): Promise<CandidateOut> =>
    api.post(`${base(item)}/slots/${slotIndex}/from-library`, { image_id: imageId }),
}

export type { SlotLibraryPage }
