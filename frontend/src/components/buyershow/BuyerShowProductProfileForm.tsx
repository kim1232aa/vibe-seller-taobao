import type { BuyerShowProductProfile } from '../../buyerShowTypes'

export function BuyerShowProductProfileForm({ profile, busy, onChange, onIdentify, onSave }: {
  profile: BuyerShowProductProfile
  busy: boolean
  onChange: (patch: Partial<BuyerShowProductProfile>) => void
  onIdentify: () => void
  onSave: () => void
}) {
  return (
    <section className="bg-white border border-gray-200 rounded-xl p-3 space-y-2 text-xs">
      <div className="flex items-center justify-between">
        <h2 className="font-bold text-gray-900">商品物理特征约束</h2>
        <button
          type="button"
          disabled={busy}
          onClick={onIdentify}
          className="px-2 py-0.5 text-[11px] font-medium bg-indigo-50 text-indigo-700 border border-indigo-200 rounded hover:bg-indigo-100 disabled:opacity-50"
        >
          AI 识别商品特征
        </button>
      </div>

      <label className="inline-flex items-center gap-1.5 text-gray-700">
        <input
          type="checkbox"
          checked={profile.enabled}
          onChange={e => onChange({ enabled: e.target.checked })}
          className="rounded border-gray-300 text-indigo-600"
        />
        <span>启用特征约束注入生成提示词</span>
      </label>

      <div className="grid grid-cols-2 gap-2">
        <input
          type="text"
          value={profile.category}
          onChange={e => onChange({ category: e.target.value })}
          placeholder="商品品类（如：家居地垫）"
          className="px-2 py-1 border border-gray-300 rounded"
        />
        <input
          type="text"
          value={profile.name}
          onChange={e => onChange({ name: e.target.value })}
          placeholder="商品名称与形态"
          className="px-2 py-1 border border-gray-300 rounded"
        />
      </div>

      <textarea
        rows={2}
        value={profile.usage}
        onChange={e => onChange({ usage: e.target.value })}
        placeholder="日常真实用途与摆放方式"
        className="w-full px-2 py-1 border border-gray-300 rounded resize-none"
      />

      <div className="flex justify-end">
        <button
          type="button"
          disabled={busy}
          onClick={onSave}
          className="px-2.5 py-1 text-[11px] bg-gray-100 hover:bg-gray-200 text-gray-800 rounded font-medium disabled:opacity-50"
        >
          保存特征
        </button>
      </div>
    </section>
  )
}
