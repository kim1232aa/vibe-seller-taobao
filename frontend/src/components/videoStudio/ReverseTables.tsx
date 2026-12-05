import { useTranslation } from 'react-i18next'
import type { ReverseResult, Transcription } from './reverseApi'

const TITLES: Record<string, [string, string]> = {
  基础设定: ['baseTable', '全片基础设定'],
  逐句脚本: ['sentenceTable', '逐句脚本表'],
  真实镜头: ['shotTable', '真实镜头拆解表'],
  镜头整理: ['scriptTable', '镜头脚本整理表'],
  视轨: ['visualTable', '迁移后视轨'],
  听轨: ['audioTable', '迁移后听轨'],
}

export function ReverseTables({ result }: { result: ReverseResult }) {
  const { t } = useTranslation()
  return <div className="space-y-3">
    <p className="text-xs text-gray-500">
      {result.model_used} · {t('videoReverse.repairCount', '修复轮数')} {result.repair_rounds_used}
    </p>
    {typeof result.tables.迁移策略 === 'string' ? <p className="text-xs whitespace-pre-wrap">{result.tables.迁移策略}</p> : null}
    {Object.entries(result.tables).map(([key, rows]) => {
      if (!Array.isArray(rows)) return null
      const title = TITLES[key]
      const caption = title ? t(`videoReverse.${title[0]}`, title[1]) : key
      const columns = rows[0] ? Object.keys(rows[0]) : []
      return <details key={key} open className="rounded-lg border border-gray-200 p-2">
        <summary className="cursor-pointer text-xs font-medium">{caption} ({rows.length})</summary>
        <div className="overflow-x-auto max-h-96 mt-2" tabIndex={0} role="region" aria-label={caption}>
          <table className="text-xs text-left border-collapse min-w-full">
            <caption className="sr-only">{caption}</caption>
            <thead><tr>{columns.map(column => <th key={column} scope="col" className="p-2 border-b whitespace-nowrap bg-gray-50">{column}</th>)}</tr></thead>
            <tbody>{rows.map((row, idx) => <tr key={idx}>{columns.map(column => <td key={column} className="p-2 border-b align-top min-w-28 max-w-sm whitespace-pre-wrap">{String(row[column] ?? '').replace(/<br\s*\/?>/gi, '\n')}</td>)}</tr>)}</tbody>
          </table>
        </div>
      </details>
    })}
    {result.frames.length > 0 ? <div className="flex gap-2 overflow-x-auto">
      {result.frames.map(frame => <figure key={frame.shot_id} className="shrink-0 w-32">
        <a href={frame.preview_url} target="_blank" rel="noreferrer"><img src={frame.preview_url} alt={`${frame.shot_id} ${frame.timestamp_sec}s`} loading="lazy" className="h-24 w-32 object-contain bg-gray-50" /></a>
        <figcaption className="text-xs">{frame.shot_id} · {frame.timestamp_sec}s</figcaption>
      </figure>)}
    </div> : null}
    {result.attempts.some(attempt => !attempt.ok) ? <details className="text-xs">
      <summary>{t('videoReverse.validationDetails', '校验与修复记录')}</summary>
      {result.attempts.map(attempt => <div key={attempt.attempt} className="p-2">
        #{attempt.attempt} {attempt.ok ? t('videoReverse.passed', '通过') : t('videoReverse.repaired', '待修复')}
        {attempt.issues.map((issue, idx) => <p key={idx}>{issue.path}: {issue.message}</p>)}
      </div>)}
    </details> : null}
  </div>
}

export function TranscriptPreview({ result }: { result: Transcription }) {
  const { t } = useTranslation()
  const statuses = {
    ok: t('videoReverse.transcribed', '转写完成'),
    skipped: t('videoReverse.skipped', '转写已跳过'),
    failed: t('videoReverse.failed', '转写失败'),
  }
  return <div className={`rounded-lg p-3 text-xs space-y-2 ${result.status === 'failed' ? 'bg-red-50 text-red-800' : 'bg-gray-50 text-gray-700'}`}>
    <p className="font-medium">{statuses[result.status]} · {result.method}</p>
    <p>{result.message}</p>
    {result.text ? <p className="whitespace-pre-wrap">{result.text}</p> : null}
    {result.segments.map((segment, idx) => <p key={idx}>{segment.start}–{segment.end}s · {segment.text}</p>)}
    {result.attempts.length > 0 ? <details>
      <summary>{t('videoReverse.channelAttempts', '转写通道尝试记录')}</summary>
      {result.attempts.map((attempt, idx) => <p key={idx}>{attempt.method}: {attempt.status} {attempt.message}</p>)}
    </details> : null}
  </div>
}
