import { useId } from 'react'
import { useTranslation } from 'react-i18next'
import type { MaterialPresetContext, MaterialPresetKey } from '../../materialCenterApi'

export function MaterialPresetFields({ values, onChange }: {
  values: MaterialPresetContext
  onChange: (key: MaterialPresetKey, value: string) => void
}) {
  const { t } = useTranslation()
  const baseId = useId()
  const fields: [MaterialPresetKey, string, string][] = [
    ['prod_name', t('materialCenter.preset.name', '商品名称'), t('materialCenter.preset.nameExample', '例如：桌面收纳盒')],
    ['style', t('materialCenter.preset.style', '拍摄风格'), t('materialCenter.preset.styleExample', '例如：浅色背景、自然光')],
    ['selling_str', t('materialCenter.preset.selling', '核心卖点'), t('materialCenter.preset.sellingExample', '例如：盖子可拆，方便取物')],
    ['pain_test', t('materialCenter.preset.test', '痛点与实测动作'), t('materialCenter.preset.testExample', '例如：用一只手打开盒盖，展示取物过程')],
    ['layers', t('materialCenter.preset.layers', '结构与材质'), t('materialCenter.preset.layersExample', '例如：可拆内托、透明外壳')],
    ['props_str', t('materialCenter.preset.props', '拍摄道具'), t('materialCenter.preset.propsExample', '例如：用铅笔作大小参照')],
    ['primary_scene', t('materialCenter.preset.primaryScene', '主要使用场景'), t('materialCenter.preset.primarySceneExample', '例如：书桌上收纳文具')],
    ['scenes_str', t('materialCenter.preset.scenes', '其他使用场景'), t('materialCenter.preset.scenesExample', '例如：抽屉整理、书架收纳')],
  ]
  return (
    <details className="mt-2 rounded border border-indigo-100 bg-white px-2.5 py-2 text-xs">
      <summary className="cursor-pointer font-medium text-indigo-800">
        {t('materialCenter.preset.manualTitle', '高级：手动补充预设变量')}
      </summary>
      <p className="mt-1.5 text-gray-600">
        {t('materialCenter.preset.manualHint', '不用全填。看到“缺少可用依据”时，找到同名变量，按商品实情补填后重新生成。留空会使用商品信息或图片识别结果。')}
      </p>
      <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
        {fields.map(([key, label, placeholder]) => (
          <div key={key} className="space-y-1">
            <label htmlFor={`${baseId}-${key}`} className="block text-gray-700">
              {label} <code className="text-[11px] text-gray-500">{`{${key}}`}</code>
            </label>
            <input
              id={`${baseId}-${key}`} name={key} value={values[key] ?? ''}
              onChange={e => onChange(key, e.target.value)} placeholder={placeholder}
              className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
            />
          </div>
        ))}
      </div>
    </details>
  )
}
