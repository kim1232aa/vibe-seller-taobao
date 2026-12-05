import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toInlinePreviewUrl } from '../mainImageWorkbench/slotUploadHelpers'
import { materialCenterApi } from '../../materialCenterApi'
import {
  hasMaterialPendingWriteback,
  isMaterialCandidateWritten,
  type MaterialCenterCandidate,
  type MaterialCenterItem,
  type MaterialTypeKey,
} from '../../materialCenterTypes'
import { MaterialSlotMenu } from './MaterialSlotMenu'

export interface MaterialCenterRowProps {
  storeId: string
  item: MaterialCenterItem
  checked: boolean
  busy: boolean
  busyLabel?: string
  onToggleSelect: (id: string) => void
  onGenerate: (
    item: MaterialCenterItem,
    mt: MaterialTypeKey,
    opts?: { referenceSlots?: number[]; targetAspect?: '1:1' | '3:4'; customPrompt?: string },
  ) => void
  onOneClickFill: (item: MaterialCenterItem) => void
  onCutoutFromWhite: (item: MaterialCenterItem, whiteCandId: string) => void
  onPurifyWhite: (item: MaterialCenterItem, candId: string) => void
  onUploadFile: (item: MaterialCenterItem, mt: MaterialTypeKey, file: File, aspect: '1:1' | '3:4') => void
  onOpenReview: (item: MaterialCenterItem, cand: MaterialCenterCandidate) => void
  onOpenCopy: (item: MaterialCenterItem) => void
  onApprove: (item: MaterialCenterItem, cand: MaterialCenterCandidate) => void
  onWithdraw: (item: MaterialCenterItem, cand: MaterialCenterCandidate) => void
  onWriteback: (item: MaterialCenterItem) => void
}

function latestCandidate(
  item: MaterialCenterItem,
  mt: MaterialTypeKey,
): MaterialCenterCandidate | null {
  const list = item.candidates.filter(c => c.material_type === mt)
  return list.find(c => c.human_review?.decision === 'approve') ?? list[0] ?? null
}

function slotBadge(
  item: MaterialCenterItem,
  cand: MaterialCenterCandidate | null,
  qianniuUrl: string | null | undefined,
  issue: string | null | undefined,
) {
  if (cand) {
    if (isMaterialCandidateWritten(item, cand)) {
      return { text: '已落位', cls: 'bg-emerald-700 text-white' }
    }
    if (cand.human_review?.decision === 'approve') {
      return { text: '已确认', cls: 'bg-emerald-600 text-white' }
    }
    if (cand.human_review?.decision === 'reject') {
      return { text: '已退回', cls: 'bg-rose-600 text-white' }
    }
    if (cand.ai_review?.verdict === 'pass') {
      return { text: 'AI通过', cls: 'bg-indigo-600 text-white' }
    }
    if (cand.ai_review?.verdict === 'reject') {
      return { text: 'AI驳回', cls: 'bg-rose-600 text-white' }
    }
    return { text: '待审核', cls: 'bg-purple-600 text-white' }
  }
  if (issue) return { text: '质量问题', cls: 'bg-rose-600 text-white' }
  if (qianniuUrl) return { text: '千牛已有', cls: 'bg-green-600 text-white' }
  return null
}

export function MaterialCenterRow({
  storeId,
  item,
  checked,
  busy,
  busyLabel,
  onToggleSelect,
  onGenerate,
  onOneClickFill,
  onCutoutFromWhite,
  onPurifyWhite,
  onUploadFile,
  onOpenReview,
  onOpenCopy,
  onApprove,
  onWithdraw,
  onWriteback,
}: MaterialCenterRowProps) {
  const { t } = useTranslation()
  const [openMenu, setOpenMenu] = useState<MaterialTypeKey | null>(null)
  const fileRef = useRef<HTMLInputElement | null>(null)
  const pendingUpload = useRef<{ mt: MaterialTypeKey; aspect: '1:1' | '3:4' }>({ mt: 'white_bg', aspect: '1:1' })

  const whiteCand = latestCandidate(item, 'white_bg')
  const transCand = latestCandidate(item, 'transparent')
  const sceneCand = latestCandidate(item, 'scene')
  const readyForWriteback = hasMaterialPendingWriteback(item) || item.status === 'ready'

  const startUpload = (mt: MaterialTypeKey, aspect: '1:1' | '3:4') => {
    pendingUpload.current = { mt, aspect }
    if (fileRef.current) {
      fileRef.current.value = ''
      fileRef.current.click()
    }
  }

  const renderSlotCell = (mt: MaterialTypeKey, cand: MaterialCenterCandidate | null) => {
    const qSlot = item.qianniu_assets?.[mt]
    const imgSrc = cand ? toInlinePreviewUrl(cand.image_url) : qSlot?.url || ''
    const badge = slotBadge(item, cand, qSlot?.url, qSlot?.issue)
    const isTrans = mt === 'transparent'

    return (
      <div className="relative inline-flex flex-col items-center gap-1">
        <div
          className={`w-20 h-20 rounded-lg border relative overflow-hidden flex items-center justify-center ${
            isTrans ? 'mc-checkerboard' : 'bg-gray-50'
          } ${
            cand?.human_review?.decision === 'approve'
              ? 'border-emerald-500 ring-1 ring-emerald-200'
              : qSlot?.issue || cand?.ai_review?.verdict === 'reject'
                ? 'border-rose-400'
                : 'border-gray-200'
          }`}
        >
          {imgSrc ? (
            <button
              type="button"
              onClick={() => (cand ? onOpenReview(item, cand) : undefined)}
              className="w-full h-full block cursor-zoom-in"
              title={cand ? '点击查看大图对比与审核' : '千牛已有素材'}
            >
              <img src={imgSrc} alt={`${item.item_id}-${mt}`} className="w-full h-full object-contain" />
            </button>
          ) : (
            <span className="text-[10px] text-gray-400">待补</span>
          )}

          {badge && (
            <span className={`pointer-events-none absolute bottom-0 inset-x-0 text-center text-[9px] py-px font-medium ${badge.cls}`}>
              {badge.text}
            </span>
          )}
        </div>

        <div className="text-[10px] text-gray-500 font-mono">
          {cand ? `${cand.width}×${cand.height}${cand.has_alpha ? ' α' : ''}` : qSlot?.status || (
            mt === 'scene'
              ? t('materialCenter.spec.emptyScene', '推荐 1440×1440 或 1440×1920')
              : t('materialCenter.spec.emptySquare', '推荐 1440×1440')
          )}
        </div>

        <button
          type="button"
          data-testid={`mc-slot-menu-btn-${item.item_id}-${mt}`}
          disabled={busy}
          onClick={() => setOpenMenu(prev => (prev === mt ? null : mt))}
          className="px-2 py-0.5 text-[10px] font-medium bg-white border border-gray-300 rounded hover:bg-gray-50 hover:text-indigo-700 disabled:opacity-50 whitespace-nowrap"
        >
          改图 ▾
        </button>

        {openMenu === mt && (
          <MaterialSlotMenu
            itemId={item.item_id}
            materialType={mt}
            candidate={cand}
            whiteBgCandidate={whiteCand}
            refs={item.reference_images}
            busy={busy}
            onClose={() => setOpenMenu(null)}
            onGenerate={opts => onGenerate(item, mt, opts)}
            onCutoutFromWhite={
              mt === 'transparent' ? wId => onCutoutFromWhite(item, wId) : undefined
            }
            onPurifyWhite={
              mt === 'white_bg' ? cId => onPurifyWhite(item, cId) : undefined
            }
            onUploadLocal={aspect => startUpload(mt, aspect)}
            onOpenReview={c => onOpenReview(item, c)}
            onApprove={c => onApprove(item, c)}
            onWithdraw={c => onWithdraw(item, c)}
          />
        )}
      </div>
    )
  }

  const copySummary = [
    item.copy_draft.sell_point_1 && `卖1: ${item.copy_draft.sell_point_1}`,
    item.copy_draft.short_title && `短题: ${item.copy_draft.short_title}`,
    item.copy_draft.item_title_8 && `8字名: ${item.copy_draft.item_title_8}`,
    item.copy_draft.recommend_reason && `推荐: ${item.copy_draft.recommend_reason}`,
  ].filter(Boolean)

  const reviewTarget = whiteCand || transCand || sceneCand

  return (
    <tr className="border-b border-gray-100 hover:bg-gray-50/70">
      <td className="py-3 px-2 align-top">
        <input
          type="file"
          ref={fileRef}
          accept="image/png,image/jpeg"
          className="hidden"
          onChange={e => {
            const file = e.target.files?.[0]
            e.target.value = ''
            if (file) onUploadFile(item, pendingUpload.current.mt, file, pendingUpload.current.aspect)
          }}
        />
        <input
          type="checkbox"
          checked={checked}
          onChange={() => onToggleSelect(item.id)}
          className="rounded border-gray-300 text-indigo-600"
        />
      </td>

      <td className="py-3 px-2.5 align-top">
        <div className="flex items-start gap-2.5">
          {item.cover_url ? (
            <img src={item.cover_url} alt={item.title} referrerPolicy="no-referrer" className="w-12 h-12 rounded border object-cover shrink-0" />
          ) : (
            <div className="w-12 h-12 rounded border bg-gray-100 shrink-0" />
          )}
          <div className="min-w-0 flex-1 space-y-1">
            <div className="font-medium text-gray-900 line-clamp-2 break-words" title={item.title}>
              {item.title}
            </div>
            <div className="flex items-center gap-1.5 flex-wrap text-[11px] text-gray-500">
              <span className="font-mono">ID: {item.item_id}</span>
              {item.shelf_status && (
                <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-700 text-[10px]">
                  {item.shelf_status === 'on_sale' ? '出售中' : item.shelf_status === 'in_stock' ? '仓库中' : item.shelf_status}
                </span>
              )}
              {typeof item.qianniu_assets?.main_count === 'number' && (
                <span className="px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 text-[10px]">
                  主图 {item.qianniu_assets.main_count}
                </span>
              )}
            </div>
            {item.reference_images.length > 0 && (
              <div className="flex flex-wrap gap-1 pt-1">
                {item.reference_images.map(r => (
                  <div key={r.slot} className="flex flex-col items-center gap-0.5">
                    <img
                      src={r.url}
                      alt={`参考 #${r.slot}`}
                      referrerPolicy="no-referrer"
                      className="w-8 h-8 rounded border object-cover"
                    />
                    <div className="flex items-center gap-0.5 text-[9px]">
                      <span>#{r.slot}</span>
                      {r.recommended && <span className="text-emerald-700 bg-emerald-50 px-0.5 rounded">推荐</span>}
                      {r.is_text_heavy && <span className="text-amber-700 bg-amber-50 px-0.5 rounded">文字多</span>}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </td>

      <td className="py-3 px-2 align-top text-center">{renderSlotCell('white_bg', whiteCand)}</td>
      <td className="py-3 px-2 align-top text-center">{renderSlotCell('transparent', transCand)}</td>
      <td className="py-3 px-2 align-top text-center">{renderSlotCell('scene', sceneCand)}</td>

      <td className="py-3 px-2.5 align-top">
        <div className="space-y-1.5">
          {copySummary.length > 0 ? (
            <ul className="space-y-0.5 text-[11px] text-gray-700">
              {copySummary.map((line, i) => (
                <li key={i} className="truncate max-w-[200px]" title={line}>{line}</li>
              ))}
            </ul>
          ) : (
            <span className="text-[11px] text-gray-400">尚未填写卖点/短标题</span>
          )}
          <div>
            <button
              type="button"
              data-testid={`mc-copy-btn-${item.item_id}`}
              onClick={() => onOpenCopy(item)}
              className="px-2 py-1 text-[11px] font-medium bg-indigo-50 text-indigo-700 border border-indigo-200 rounded hover:bg-indigo-100 whitespace-nowrap"
            >
              编辑 / AI生成文案
            </button>
          </div>
        </div>
      </td>

      <td className="py-3 px-2.5 align-top">
        <div className="flex flex-col gap-1.5 items-start">
          {readyForWriteback && (
            <button
              type="button"
              data-testid={`mc-writeback-btn-${item.item_id}`}
              disabled={busy}
              onClick={() => onWriteback(item)}
              className="px-2.5 py-1 text-xs font-medium bg-emerald-600 text-white rounded hover:bg-emerald-700 disabled:opacity-50 whitespace-nowrap"
            >
              {busy ? (busyLabel || '处理中…') : '补到千牛（落位）'}
            </button>
          )}
          <button
            type="button"
            disabled={busy}
            onClick={() => onOneClickFill(item)}
            className="px-2.5 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50 whitespace-nowrap"
          >
            {busy ? (busyLabel || '处理中…') : '一键补齐缺项'}
          </button>
          {item.last_error && (
            <p className="text-[11px] text-rose-600 leading-snug max-w-[200px] break-words">
              {item.last_error}
            </p>
          )}
          {reviewTarget && (
            <button
              type="button"
              onClick={() => onOpenReview(item, reviewTarget)}
              className="px-2.5 py-1 text-xs font-medium bg-purple-600 text-white rounded hover:bg-purple-700 whitespace-nowrap"
            >
              看图审核
            </button>
          )}
          <div className="flex flex-wrap gap-1.5">
            <a
              href={materialCenterApi.archiveUrl(storeId, item.item_id)}
              download={`materials_${item.item_id}.zip`}
              className="px-2 py-0.5 text-[11px] bg-blue-50 text-blue-700 border border-blue-200 rounded hover:bg-blue-100 whitespace-nowrap"
            >
              下载素材包(.zip)
            </a>
            <a
              href={`https://item.upload.taobao.com/sell/partEdit/publish.htm?partEditScene=material&itemId=${encodeURIComponent(item.item_id)}`}
              target="_blank"
              rel="noreferrer"
              className="px-2 py-0.5 text-[11px] bg-gray-100 text-gray-700 border border-gray-200 rounded hover:bg-gray-200 whitespace-nowrap"
            >
              千牛编辑页 ↗
            </a>
          </div>
        </div>
      </td>
    </tr>
  )
}
