import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { collectApi } from '../../api'
import type { CollectedItemDetail, Store } from '../../types'
import { CollectedItemDetailPanel } from '../collect/CollectedItemDetailPanel'
import { HumanTakeover } from '../collect/HumanTakeover'
import type { CollectTakeoverBlock } from '../collect/humanTakeoverApi'
import { crossPlatformApi } from './competitorApi'
import type {
  CrossPlatformCollectOutcome,
  CrossPlatformCollectResult,
  CrossPlatformSupport,
} from './competitorTypes'

const fieldClass =
  'w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white text-xs'
const primaryClass =
  'rounded bg-slate-800 px-2.5 py-1 text-xs text-white hover:bg-slate-700 disabled:opacity-50'
const buttonClass =
  'rounded border border-gray-300 bg-white px-2.5 py-1 text-xs hover:bg-gray-50 disabled:opacity-50'

export interface CrossPlatformCollectCardProps {
  stores?: Store[]
  storeId?: string | null
  canTakeOver?: boolean
  onCollected?: (recordId: string) => void
  onRecordUpdated?: (recordId: string) => void
  className?: string
}

function detailText(detail: Record<string, unknown>, key: string): string {
  const value = detail[key]
  return value === null || value === undefined ? '' : String(value)
}

function detailCount(detail: Record<string, unknown>, key: string): number {
  const value = detail[key]
  return Array.isArray(value) ? value.length : 0
}

export function CrossPlatformCollectCard({
  stores = [],
  storeId = null,
  canTakeOver = true,
  onCollected,
  onRecordUpdated,
  className = '',
}: CrossPlatformCollectCardProps) {
  const { t } = useTranslation()
  const [support, setSupport] = useState<CrossPlatformSupport | null>(null)
  const [url, setUrl] = useState('')
  const [platform, setPlatform] = useState('')
  const [priceUnit, setPriceUnit] = useState('yuan')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<CrossPlatformCollectResult | null>(null)
  const [takeover, setTakeover] = useState<CollectTakeoverBlock | null>(null)
  const [record, setRecord] = useState<CollectedItemDetail | null>(null)
  const [opening, setOpening] = useState(false)

  useEffect(() => {
    void (async () => {
      try {
        setSupport(await crossPlatformApi.support())
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err))
      }
    })()
  }, [])

  const showResult = (res: CrossPlatformCollectOutcome) => {
    if ('record_id' in res) {
      setTakeover(null)
      setResult(res)
      onCollected?.(res.record_id)
    } else {
      setResult(null)
      setTakeover(res)
    }
  }

  const runCollect = async () => {
    if (!url.trim() || busy) return
    setBusy(true)
    setError(null)
    setRecord(null)
    setResult(null)
    setTakeover(null)
    try {
      showResult(await crossPlatformApi.collect({
        url: url.trim(),
        platform: platform || undefined,
        store_id: storeId || undefined,
        price_unit: priceUnit,
        human_takeover: canTakeOver,
      }))
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const retryCollect = async (id: string) => {
    setBusy(true)
    setError(null)
    try {
      showResult(await crossPlatformApi.retry(id))
    } finally {
      setBusy(false)
    }
  }

  const openPreview = useCallback(async () => {
    if (!result) return
    setOpening(true)
    setError(null)
    try {
      setRecord(await collectApi.getRecord(result.record_id))
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setOpening(false)
    }
  }, [result])

  const ksSelected =
    platform === 'kuaishou' || /kwaixiaodian|kuaishou/i.test(url)

  return (
    <div className={`space-y-3 text-xs ${className}`}>
      <div className="rounded border border-gray-200 p-2.5">
        <div className="mb-1 font-medium text-gray-700">
          {t('competitor.crossTitle', '京东 / 快手商品采集（只读）')}
        </div>
        <p className="mb-1.5 text-gray-500">
          {support?.risk_notice ||
            t(
              'competitor.crossNotice',
              '用真实浏览器打开商品页，被动读取页面自己发出的响应；不伪造 h5st / __NS_hxfalcon / kww 签名，不绕过风控。',
            )}
        </p>
        <div className="flex flex-wrap gap-1.5">
          <input
            className={`${fieldClass} flex-1 min-w-[16rem]`}
            placeholder={t(
              'competitor.crossPlaceholder',
              '粘贴京东 item.jd.com 或快手小店商品链接',
            )}
            value={url}
            onChange={event => setUrl(event.target.value)}
          />
          <select
            className={`${fieldClass} w-auto`}
            value={platform}
            onChange={event => setPlatform(event.target.value)}
          >
            <option value="">
              {t('competitor.crossAuto', '按链接自动判断')}
            </option>
            <option value="jd">{t('competitor.crossJd', '京东')}</option>
            <option value="kuaishou">
              {t('competitor.crossKs', '快手小店')}
            </option>
          </select>
          {ksSelected && (
            <select
              className={`${fieldClass} w-auto`}
              value={priceUnit}
              onChange={event => setPriceUnit(event.target.value)}
            >
              <option value="yuan">
                {t('competitor.crossUnitYuan', '价格按元（默认）')}
              </option>
              <option value="fen">
                {t('competitor.crossUnitFen', '价格按分（÷100）')}
              </option>
            </select>
          )}
          <button
            type="button"
            className={primaryClass}
            disabled={busy || !url.trim()}
            onClick={() => void runCollect()}
          >
            {busy
              ? t('competitor.crossCollecting', '采集中…')
              : t('competitor.crossCollect', '采集')}
          </button>
        </div>
        {support && (
          <ul className="mt-1.5 space-y-0.5 text-gray-500">
            {support.platforms.map(row => (
              <li key={row.platform}>
                <span className="font-medium text-gray-700">{row.label}</span>
                {' · '}
                <span
                  className={
                    row.verified_fields
                      ? 'rounded bg-emerald-100 px-1.5 py-0.5 text-emerald-800'
                      : 'rounded bg-amber-100 px-1.5 py-0.5 text-amber-800'
                  }
                >
                  {row.verified_fields
                    ? t('competitor.crossVerified', '字段已核实')
                    : t('competitor.crossUnverified', '字段未验证')}
                </span>
                {' · '}
                {row.notes}
              </li>
            ))}
          </ul>
        )}
      </div>

      {error && (
        <div className="rounded border border-rose-300 bg-rose-50 px-2.5 py-2 text-rose-700">
          {error}
        </div>
      )}

      {takeover && (
        <HumanTakeover
          key={takeover.takeover_id}
          access={takeover}
          canTakeOver={canTakeOver}
          disabled={busy}
          openPage={crossPlatformApi.humanPage}
          retry={retryCollect}
        />
      )}

      {result && (
        <div className="rounded border border-gray-200 p-2.5">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="rounded bg-slate-800 px-1.5 py-0.5 text-white">
              {result.platform === 'jd'
                ? t('competitor.crossJd', '京东')
                : t('competitor.crossKs', '快手小店')}
            </span>
            <span className="font-medium text-gray-800">
              {detailText(result.detail, 'title') || result.item_id}
            </span>
            <span className="text-gray-400">{result.item_id}</span>
            <button
              type="button"
              className={`${buttonClass} ml-auto`}
              disabled={opening}
              onClick={() => void openPreview()}
            >
              {opening
                ? t('competitor.crossOpening', '打开中…')
                : t('competitor.crossPreview', '打开发布预览')}
            </button>
          </div>
          <div className="mt-1 flex flex-wrap gap-3 text-gray-600">
            <span>
              {t('competitor.crossPrice', '价格')}：
              {detailText(result.detail, 'price') || '--'}
            </span>
            <span>
              {t('competitor.crossImages', '主图')}：
              {detailCount(result.detail, 'images')}
            </span>
            <span>
              {t('competitor.crossDescImages', '详情图')}：
              {detailCount(
                (result.detail.desc || {}) as Record<string, unknown>,
                'images',
              )}
            </span>
            <span>
              SKU：{detailCount(result.detail, 'skus')}
            </span>
            <span>
              {t('competitor.crossRecord', '采集记录')}：{result.record_id}
            </span>
          </div>
          {result.notes.length > 0 && (
            <ul className="mt-1 list-disc pl-4 text-amber-700">
              {result.notes.map(note => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      {record && (
        <CollectedItemDetailPanel
          record={record}
          stores={stores}
          onRefreshCollect={() => void openPreview()}
          onRecordUpdated={recordId => onRecordUpdated?.(recordId)}
          onClose={() => setRecord(null)}
        />
      )}
    </div>
  )
}