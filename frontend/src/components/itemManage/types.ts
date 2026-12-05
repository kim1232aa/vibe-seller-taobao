export type Scope = 'on_sale' | 'inventory' | 'recycle'
export type Operation = 'up' | 'down' | 'delete' | 'restore'
export interface ItemSnapshot { item_id: string; title: string; scope: Scope; price: string | null; stock: number | null }
export interface PlanRow {
  item_id: string
  before?: ItemSnapshot
  target_scope?: Scope
  changes?: Record<string, { before: unknown; after: unknown }>
  expected?: Record<string, unknown>
  after: ItemSnapshot | null
  status: string
  message: string
}
export interface Plan { id: string; kind: 'action' | 'excel'; operation?: Operation; state: string; confirmation: string; rows: PlanRow[]; warnings: string[]; expires_at: string; steps?: string[]; unexpected_result_ids?: string[] }
export interface Capabilities { excel_available: boolean; steps: string[]; warnings: string[] }
export interface DownloadFile { filename: string; content_base64: string }
export interface Workbook {
  workbook_id: string
  headers: string[]
  identity_column: string
  rows: { item_id: string; cells: Record<string, unknown> }[]
  columns: Record<'price' | 'stock' | 'title', string>
  warnings: string[]
  download?: DownloadFile
}
export interface HealthCandidate { item_id: string; title: string; selectable: boolean; reasons: string[]; score: Record<string, number>; tags: string[] }
export interface ActionBody { operation: Operation; item_ids: string[]; source_scope: Scope; options: { item_id_key: 'itemIds' | 'auctionids' } }
export interface ExcelBody {
  workbook_id: string
  item_ids: string[]
  columns: Partial<Record<'price' | 'stock' | 'title', string>>
  rules: { price_factor?: string; stock_value?: number; title_prefix: string; title_suffix: string; title_find: string; title_replace: string }
  edits: { item_id: string; fields: Record<string, string> }[]
}
