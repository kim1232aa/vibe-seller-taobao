// F1 类目核对与合规建议：发布配置里的显式开关 + 核对结论展示。
// 默认关闭；建议仅来自店铺已授权且与商品实际属性匹配的类目，绝不把
// 商品改报为不相干类目绕过授权/资质/额度。结论从预览响应的
// goods_state.categoryFallback 读回，采纳/纠正都由人工确认。
import { useState } from 'react'
import { useTranslation } from 'react-i18next'

export interface CategoryFallbackDraft {
  enabled: boolean
  whitelistText: string
  presetsText: string
  brandId: string
  selectedCatId: string
}

export interface FallbackWhitelistRow {
  cat_id: string
  cat_name?: string
  cat_name_path?: string
  leaf?: boolean | null
  brand_id?: string
  keywords?: string[]
}

export interface FallbackPresetRow {
  target_cat_id: string
  r_cat_id: string
}

export interface CategoryFallbackValue {
  enabled: boolean
  whitelist: FallbackWhitelistRow[]
  presets: FallbackPresetRow[]
  brand_id?: string
  selected_cat_id?: string | null
}

export interface CategoryFallbackDecision {
  applied: boolean
  suggested: boolean
  authorized: boolean
  rule: string
  original_cat_id: string
  original_cat_name: string
  replacement_cat_id: string | null
  replacement_cat_name: string
  replacement_cat_name_path: string
  reason: string
  guidance: string
  error_code: string | null
  candidate_count: number
  matched_keywords: string[]
  unverified: string[]
}

const fieldClass =
  'w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white text-xs'
const btnClass =
  'px-3 py-1.5 rounded border border-gray-300 bg-white hover:bg-gray-50 text-xs'

function parseWhitelist(text: string): FallbackWhitelistRow[] {
  return text
    .split(/\r?\n/)
    .map(line => line.trim())
    .filter(Boolean)
    .map(line => {
      const [catId, catName, leaf, brandId, keywords] = line
        .split(/[,，]/)
        .map(part => part.trim())
      return {
        cat_id: catId,
        cat_name: catName || '',
        leaf: leaf === '1' ? true : leaf === '0' ? false : null,
        brand_id: brandId || '',
        keywords: keywords
          ? keywords.split(/[;；、]/).map(k => k.trim()).filter(Boolean)
          : [],
      }
    })
    .filter(row => /^\d+$/.test(row.cat_id))
}

function parsePresets(text: string): FallbackPresetRow[] {
  return text
    .split(/\r?\n/)
    .map(line => line.trim())
    .filter(Boolean)
    .map(line => {
      const [target, replacement] = line.split(/[,，]/).map(part => part.trim())
      return { target_cat_id: target, r_cat_id: replacement }
    })
    .filter(row => /^\d+$/.test(row.target_cat_id) && /^\d+$/.test(row.r_cat_id))
}

export function CategoryFallbackSettings({
  value,
  onChange,
  decision,
  draft,
  onDraftChange,
}: {
  value: CategoryFallbackValue | null
  onChange: (next: CategoryFallbackValue | null) => void
  decision?: CategoryFallbackDecision | null
  draft?: CategoryFallbackDraft | null
  onDraftChange?: (next: CategoryFallbackDraft) => void
}) {
  const { t } = useTranslation()
  const [enabled, setEnabled] = useState(
    draft ? draft.enabled : Boolean(value?.enabled),
  )
  const [whitelistText, setWhitelistText] = useState(
    draft
      ? draft.whitelistText
      : (value?.whitelist || [])
          .map(r => [
            r.cat_id,
            r.cat_name || '',
            r.leaf == null ? '' : r.leaf ? '1' : '0',
            r.brand_id || '',
            (r.keywords || []).join(';'),
          ].join(','))
          .join('\n'),
  )
  const [presetsText, setPresetsText] = useState(
    draft
      ? draft.presetsText
      : (value?.presets || [])
          .map(r => `${r.target_cat_id},${r.r_cat_id}`)
          .join('\n'),
  )
  const [brandId, setBrandId] = useState(
    draft ? draft.brandId : (value?.brand_id || ''),
  )
  const [selectedCatId, setSelectedCatId] = useState(
    draft ? draft.selectedCatId : (value?.selected_cat_id || ''),
  )

  const emit = (next: {
    enabled?: boolean
    whitelistText?: string
    presetsText?: string
    brandId?: string
    selectedCatId?: string
  }) => {
    const on = next.enabled ?? enabled
    const nextWhitelistText = next.whitelistText ?? whitelistText
    const nextPresetsText = next.presetsText ?? presetsText
    const nextBrandId = next.brandId ?? brandId
    const nextSelectedCatId = next.selectedCatId ?? selectedCatId
    onDraftChange?.({
      enabled: on,
      whitelistText: nextWhitelistText,
      presetsText: nextPresetsText,
      brandId: nextBrandId,
      selectedCatId: nextSelectedCatId,
    })
    if (!on) {
      onChange(null)
      return
    }
    onChange({
      enabled: true,
      whitelist: parseWhitelist(nextWhitelistText),
      presets: parsePresets(nextPresetsText),
      brand_id: nextBrandId.trim(),
      selected_cat_id: nextSelectedCatId.trim() || null,
    })
  }

  const canAdopt =
    Boolean(decision && decision.replacement_cat_id && !decision.applied)
  const matchedKeywords = Array.isArray(decision?.matched_keywords)
    ? decision.matched_keywords
    : []
  const unverifiedNotes = Array.isArray(decision?.unverified)
    ? decision.unverified
    : []

  return (
    <div className="space-y-3 text-xs text-gray-800">
      <div className="p-3 rounded-lg border border-red-300 bg-red-50 text-red-700">
        {t(
          'categoryFallback.risk',
          '类目核对与合规建议：建议仅来自店铺已授权且与商品实际属性匹配的类目，不会把商品改报为不相干类目来绕过授权、资质或额度核验。一级类目商品数有上限，遇到限额请调整经营或向平台申请，不要错放规避。默认关闭，开启后每次调整都必须在发布预览里人工确认。',
        )}
      </div>

      <label className="flex items-center gap-1.5">
        <input
          type="checkbox"
          checked={enabled}
          onChange={e => {
            setEnabled(e.target.checked)
            emit({ enabled: e.target.checked })
          }}
        />
        <span className="font-medium">
          {t('categoryFallback.enable', '启用类目核对与合规建议（目标类目未授权时，建议已授权且属性相符的类目）')}
        </span>
      </label>

      {enabled && (
        <div className="space-y-2 p-3 border border-gray-200 rounded-lg bg-gray-50/60">
          <label className="space-y-1 block">
            <span>
              {t(
                'categoryFallback.whitelist',
                '授权白名单（每行：类目ID,类目名,是否叶子1/0,品牌ID可空,属性词可空用;分隔；来自 grantcat.list 或手工录入）',
              )}
            </span>
            <textarea
              aria-label={t('categoryFallback.whitelist', '授权白名单')}
              rows={4}
              className={fieldClass}
              value={whitelistText}
              onChange={e => {
                setWhitelistText(e.target.value)
                emit({ whitelistText: e.target.value })
              }}
              placeholder={'50008888,半身裙,1,,裙;半身裙\n50009999,女包,1,'}
            />
          </label>
          <label className="space-y-1 block">
            <span>
              {t(
                'categoryFallback.presets',
                '人工预设映射（每行：目标类目ID,替换类目ID；仍须已授权且属性相符才生效）',
              )}
            </span>
            <textarea
              aria-label={t('categoryFallback.presets', '人工预设映射')}
              rows={2}
              className={fieldClass}
              value={presetsText}
              onChange={e => {
                setPresetsText(e.target.value)
                emit({ presetsText: e.target.value })
              }}
              placeholder={'50012345,50008888'}
            />
          </label>
          <div className="grid grid-cols-2 gap-2">
            <label className="space-y-1">
              <span>{t('categoryFallback.brandId', '商品品牌 ID（可空，用于品牌权限过滤）')}</span>
              <input
                aria-label={t('categoryFallback.brandId', '商品品牌 ID')}
                className={fieldClass}
                value={brandId}
                onChange={e => {
                  setBrandId(e.target.value)
                  emit({ brandId: e.target.value })
                }}
              />
            </label>
            <label className="space-y-1">
              <span>{t('categoryFallback.selected', '人工确认的合规类目 ID（采纳建议或纠正后回填，执行用）')}</span>
              <input
                aria-label={t('categoryFallback.selected', '人工确认的合规类目 ID')}
                className={fieldClass}
                value={selectedCatId}
                onChange={e => {
                  setSelectedCatId(e.target.value)
                  emit({ selectedCatId: e.target.value })
                }}
              />
            </label>
          </div>
          <p className="text-gray-500">
            {t(
              'categoryFallback.shapeNote',
              'grantcat.list / grantbrand.list 响应结构未验证（笔记仅确证 URL）；属性匹配为本地启发式，非平台核验。白名单可手工录入，建议仅供人工确认。',
            )}
          </p>
        </div>
      )}

      {decision && (
        <div
          className={`p-3 rounded-lg border ${
            decision.applied
              ? 'border-green-300 bg-green-50 text-green-800'
              : decision.suggested
                ? 'border-amber-300 bg-amber-50 text-amber-800'
                : 'border-gray-200 bg-gray-50 text-gray-600'
          }`}
        >
          <p className="font-medium">
            {t('categoryFallback.decision', '核对结论：')}
            {decision.original_cat_name || decision.original_cat_id || '—'}
            {decision.authorized
              ? t('categoryFallback.authorized', '（已授权）')
              : t('categoryFallback.notAuthorized', '（未授权）')}
            {decision.replacement_cat_id
              ? ` → ${decision.replacement_cat_name || decision.replacement_cat_id}`
              : ''}
          </p>
          {decision.replacement_cat_name_path && (
            <p>{decision.replacement_cat_name_path}</p>
          )}
          <p>{decision.reason}</p>
          {matchedKeywords.length > 0 && (
            <p>
              {t('categoryFallback.matched', '匹配属性词：')}
              {matchedKeywords.join('、')}
            </p>
          )}
          {decision.guidance && (
            <p className="font-medium">{decision.guidance}</p>
          )}
          {decision.error_code && (
            <p>{t('categoryFallback.errorCode', '平台错误码：')}{decision.error_code}</p>
          )}
          {unverifiedNotes.map((note, i) => (
            <p key={i} className="text-gray-500">{note}</p>
          ))}
          {canAdopt && (
            <button
              type="button"
              className={`${btnClass} mt-2`}
              onClick={() => {
                const id = decision.replacement_cat_id || ''
                setSelectedCatId(id)
                emit({ selectedCatId: id })
              }}
            >
              {t('categoryFallback.adopt', '采纳此类目（确认商品确实属于该类目后执行）')}
            </button>
          )}
        </div>
      )}
    </div>
  )
}