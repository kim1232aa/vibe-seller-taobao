import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { MaterialPresetContext, MaterialPresetKey } from '../../materialCenterApi'
import { MaterialPresetFields } from './MaterialPresetFields'

import { MaterialPresetEditor } from './MaterialPresetEditor'
import { useMaterialPresetCatalog } from './useMaterialPresetCatalog'

export interface MaterialCreativeOptionsProps {
  storeId: string
  presetSlotId: string
  setPresetSlotId: (value: string) => void
  presetContext: MaterialPresetContext
  onPresetField: (key: MaterialPresetKey, value: string) => void
  textMode: 'none' | 'overlay'
  setTextMode: (value: 'none' | 'overlay') => void
  title: string
  setTitle: (value: string) => void
  subtitle: string
  setSubtitle: (value: string) => void
  tags: string
  setTags: (value: string) => void
}

export function MaterialCreativeOptions(p: MaterialCreativeOptionsProps) {
  const { t } = useTranslation()
  const tagsId = useId()
  const style = p.presetContext.style ?? ''
  const { catalog, reload, loadError, afterMutation } = useMaterialPresetCatalog(p.storeId)
  const { presets, style_presets: stylePresets } = catalog
  const [editorBusy, setEditorBusy] = useState(false)
  return (
    <details data-testid="mc-creative-options" className="rounded-lg border border-indigo-100 bg-indigo-50/40 px-3 py-2">
      <summary className="cursor-pointer text-xs font-medium text-indigo-800">
        场景图高级选项（构图预设 / 中文压字，默认不启用）
      </summary>
      <div className="mt-2 grid grid-cols-1 md:grid-cols-3 gap-2 text-xs">
        <label className="space-y-1">
          <span className="text-gray-600">构图预设</span>
          <select
            value={p.presetSlotId} disabled={editorBusy}
            onChange={e => p.setPresetSlotId(e.target.value)}
            className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
          >
            <option value="">不使用预设（保持原方式）</option>
            {presets.map(preset => (
              <option key={preset.slot_id} value={preset.slot_id}>
                {preset.is_custom ? t('materialCenter.editor.customTitle', '{{title}}（已自定义）', { title: preset.title }) : preset.title}
              </option>
            ))}
          </select>
        </label>
        <label className="space-y-1">
          <span className="text-gray-600">视觉风格</span>
          <select
            value={style}
            onChange={e => p.onPresetField('style', e.target.value)}
            disabled={!p.presetSlotId}
            className="w-full px-2 py-1 border border-gray-300 rounded bg-white disabled:opacity-50"
          >
            <option value="">{t('materialCenter.preset.defaultStyle', '默认 / 不额外指定')}</option>
            {style && !Object.hasOwn(stylePresets, style) && <option value={style}>{t('materialCenter.preset.customStyle', '自定义：{{style}}', { style })}</option>}
            {Object.entries(stylePresets).map(([name, desc]) => (
              <option key={name} value={name}>{name}（{desc}）</option>
            ))}
          </select>
        </label>
        <label className="space-y-1">
          <span className="text-gray-600">中文压字</span>
          <select
            value={p.textMode}
            onChange={e => p.setTextMode(e.target.value as 'none' | 'overlay')}
            className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
          >
            <option value="none">不压字（默认）</option>
            <option value="overlay">生成无字底图后压真实中文</option>
          </select>
        </label>
      </div>
      {loadError && <div className="mt-2 flex items-center gap-2 text-xs text-amber-800">
        <span>{t('materialCenter.editor.loadError', '预设列表未能刷新：{{error}}', { error: loadError })}</span>
        <button type="button" disabled={editorBusy} onClick={() => void reload()} className="rounded border px-2 py-1">{t('materialCenter.editor.reload', '刷新预设')}</button>
      </div>}
      {presets.length > 0 && <MaterialPresetEditor storeId={p.storeId} presets={presets} selectedId={p.presetSlotId}
        afterMutation={afterMutation} loadError={loadError} onBusy={setEditorBusy} onRemoved={() => p.setPresetSlotId('')} />}
      {p.presetSlotId && <MaterialPresetFields values={p.presetContext} onChange={p.onPresetField} />}
      {p.textMode === 'overlay' && (
        <div className="mt-2 grid grid-cols-1 items-start md:grid-cols-3 gap-2 text-xs">
          <label className="space-y-1">
            <span className="block text-gray-600">{t('materialCenter.overlay.title', '主标题')}</span>
            <input
              value={p.title} maxLength={16} onChange={e => p.setTitle(e.target.value)}
              placeholder={t('materialCenter.overlay.titleHint', '主标题（≤16 字，可留空用现有卖点）')}
              className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
            />
          </label>
          <label className="space-y-1">
            <span className="block text-gray-600">{t('materialCenter.overlay.subtitle', '副标题')}</span>
            <input
              value={p.subtitle} maxLength={28} onChange={e => p.setSubtitle(e.target.value)}
              placeholder={t('materialCenter.overlay.subtitleHint', '副标题（≤28 字）')}
              className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
            />
          </label>
          <div className="space-y-1">
            <label htmlFor={tagsId} className="block text-gray-600">{t('materialCenter.overlay.tags', '卖点标签')}</label>
            <input
              id={tagsId} value={p.tags} maxLength={28} aria-describedby={`${tagsId}-count`}
              onChange={e => p.setTags(e.target.value)}
              placeholder={t('materialCenter.overlay.tagsHint', '卖点标签，用 / 分隔')}
              className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
            />
            <p id={`${tagsId}-count`} className="text-[11px] text-gray-500">
              {t('materialCenter.overlay.tagsCount', '{{used}} / 28 字（含分隔符）', { used: p.tags.length })}
            </p>
          </div>
        </div>
      )}
      <p className="mt-2 text-[11px] text-gray-500">仅作用于场景图；白底图和透明图不受影响。压字后的成品仍须通过 AI 审核与人工确认。</p>
    </details>
  )
}
