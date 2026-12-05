import { useTranslation } from 'react-i18next'

export interface RejectSuggestionOption {
  id: string
  i18nKey: string
  defaultLabel: string
}

// eslint-disable-next-line react-refresh/only-export-components
export const MAIN_34_REJECT_SUGGESTIONS: readonly RejectSuggestionOption[] = [
  {
    id: 'appearance_color',
    i18nKey: 'mainImageWorkbench.rejectSuggestions.appearanceColorMismatch',
    defaultLabel: '商品外观/颜色有偏差',
  },
  {
    id: 'subject_distorted',
    i18nKey: 'mainImageWorkbench.rejectSuggestions.subjectDistortedOrSmall',
    defaultLabel: '主体变形或比例偏小',
  },
  {
    id: 'original_text',
    i18nKey: 'mainImageWorkbench.rejectSuggestions.originalTextCorrupted',
    defaultLabel: '原有文字被改坏/乱码',
  },
  {
    id: 'extra_text',
    i18nKey: 'mainImageWorkbench.rejectSuggestions.extraTextOverlay',
    defaultLabel: '出现多余文字/牛皮癣',
  },
  {
    id: 'cluttered_bg',
    i18nKey: 'mainImageWorkbench.rejectSuggestions.clutteredBgOrBorder',
    defaultLabel: '背景杂乱或白边明显',
  },
  {
    id: 'too_similar',
    i18nKey: 'mainImageWorkbench.rejectSuggestions.tooSimilarToRef',
    defaultLabel: '与参考图过于雷同',
  },
  {
    id: 'violation',
    i18nKey: 'mainImageWorkbench.rejectSuggestions.suspectedViolation',
    defaultLabel: '疑似违规词/违禁元素',
  },
]

// eslint-disable-next-line react-refresh/only-export-components
export const MATERIAL_REJECT_SUGGESTIONS: readonly RejectSuggestionOption[] = [
  {
    id: 'not_pure_white',
    i18nKey: 'mainImageWorkbench.rejectSuggestions.notPureWhiteBg',
    defaultLabel: '背景不够纯白/有灰边',
  },
  {
    id: 'rough_edge',
    i18nKey: 'mainImageWorkbench.rejectSuggestions.roughEdgeOrOverCutout',
    defaultLabel: '边缘毛刺或主体抠穿',
  },
  {
    id: 'promo_or_human',
    i18nKey: 'mainImageWorkbench.rejectSuggestions.promoTextOrHumanParts',
    defaultLabel: '残留促销文字/人体肢体',
  },
  {
    id: 'product_mismatch',
    i18nKey: 'mainImageWorkbench.rejectSuggestions.productMismatch',
    defaultLabel: '商品外观与原图不符',
  },
  {
    id: 'collage_or_violation',
    i18nKey: 'mainImageWorkbench.rejectSuggestions.collageBorderOrViolation',
    defaultLabel: '疑似拼图/白边/违规元素',
  },
]

// eslint-disable-next-line react-refresh/only-export-components
export function appendSuggestion(current: string, chip: string): string {
  const cleanChip = chip.trim()
  if (!cleanChip) return current
  const existing = current
    .split(/[；;]/)
    .map(part => part.trim())
    .filter(Boolean)
  if (existing.includes(cleanChip)) {
    return current
  }
  const base = current.trim().replace(/[；;]+$/, '')
  return base ? `${base}；${cleanChip}` : cleanChip
}

export interface RejectSuggestionChipsProps {
  suggestions: readonly (RejectSuggestionOption | string)[]
  value: string
  onChange: (next: string) => void
  testIdPrefix?: string
  compact?: boolean
}

export function RejectSuggestionChips({
  suggestions,
  value,
  onChange,
  testIdPrefix,
  compact = false,
}: RejectSuggestionChipsProps) {
  const { t } = useTranslation()
  const activeTokens = new Set(
    value
      .split(/[；;]/)
      .map(part => part.trim())
      .filter(Boolean),
  )

  return (
    <div className="flex flex-wrap gap-1">
      {suggestions.map((item, idx) => {
        const label = typeof item === 'string' ? item : t(item.i18nKey, item.defaultLabel)
        const selected = activeTokens.has(label)
        return (
          <button
            key={typeof item === 'string' ? `${idx}-${item}` : item.id}
            type="button"
            data-testid={testIdPrefix ? `${testIdPrefix}-${idx}` : undefined}
            aria-pressed={selected}
            onClick={() => onChange(appendSuggestion(value, label))}
            className={`rounded border transition-colors text-left leading-tight ${
              compact ? 'px-1.5 py-0.5 text-[10px]' : 'px-2 py-0.5 text-[11px]'
            } ${
              selected
                ? 'bg-rose-100 border-rose-400 text-rose-800 font-medium'
                : 'bg-gray-50 border-gray-200 text-gray-700 hover:bg-rose-50 hover:border-rose-300 hover:text-rose-700'
            }`}
          >
            {label}
          </button>
        )
      })}
    </div>
  )
}
