import { useRef, useState } from 'react'
import { modelOptionLabel } from '../mainImageWorkbench/workbenchOptions'
import { formatVideoStudioError, videoStudioApi } from '../../videoStudioApi'
import type {
  CharacterEthnicity,
  CharacterGender,
  CharacterProfile,
  StudioCatalog,
  VideoProject,
} from '../../videoStudioTypes'

export interface CharacterAssetBoardPanelProps {
  project: VideoProject
  catalog: StudioCatalog | null
  busy: boolean
  onProjectUpdated: (project: VideoProject) => void
  onNotice: (notice: { type: 'info' | 'success' | 'error'; text: string }) => void
}

const DEFAULT_ETHNICITIES = [
  { id: 'asian', label: '亚洲裔' },
  { id: 'european', label: '欧洲裔' },
  { id: 'american', label: '美洲裔' },
  { id: 'african', label: '非裔' },
  { id: 'latino', label: '拉美裔' },
]

const DEFAULT_GENDERS = [
  { id: 'female', label: '女性' },
  { id: 'male', label: '男性' },
]

function originBadge(origin: CharacterProfile['source_origin']): {
  label: string
  cls: string
} {
  if (origin === 'own_upload') {
    return { label: '自有上传参考', cls: 'bg-emerald-100 text-emerald-800' }
  }
  if (origin === 'own_local') {
    return { label: '安全路径授权参考', cls: 'bg-emerald-100 text-emerald-800' }
  }
  if (origin === 'synthetic_ai') {
    return { label: 'AI 合成虚拟角色板', cls: 'bg-indigo-100 text-indigo-800' }
  }
  return { label: '待上传或合成', cls: 'bg-gray-100 text-gray-600' }
}

export function CharacterAssetBoardPanel({
  project,
  catalog,
  busy,
  onProjectUpdated,
  onNotice,
}: CharacterAssetBoardPanelProps) {
  const board = project.characters
  const [characters, setCharacters] = useState<CharacterProfile[]>(
    board?.characters ?? [],
  )
  const discoveryNotes = board?.discovery_notes ?? ''
  const [genModel, setGenModel] = useState(
    catalog?.models.default_generation_model ?? '',
  )
  const [reviewModel, setReviewModel] = useState(
    catalog?.models.default_review_model ?? '',
  )
  const [localPaths, setLocalPaths] = useState<Record<string, string>>({})
  const [working, setWorking] = useState(false)
  const fileInputsRef = useRef<Record<string, HTMLInputElement | null>>({})

  const ethnicities =
    catalog?.character_fragments?.ethnicities ?? DEFAULT_ETHNICITIES
  const genders = catalog?.character_fragments?.genders ?? DEFAULT_GENDERS
  const genModels = catalog?.models.generation_models ?? []
  const reviewModels = catalog?.models.review_models ?? []
  const disabled = busy || working

  const runAction = async (fn: () => Promise<void>, okText?: string) => {
    setWorking(true)
    try {
      await fn()
      if (okText) onNotice({ type: 'success', text: okText })
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setWorking(false)
    }
  }

  const updateChar = (idx: number, patch: Partial<CharacterProfile>) => {
    setCharacters(prev => prev.map((c, i) => (i === idx ? { ...c, ...patch } : c)))
  }

  const addEmptyChar = () => {
    if (characters.length >= 4) return
    const nextIdx = characters.length + 1
    setCharacters(prev => [
      ...prev,
      {
        char_id: `char_${nextIdx}`,
        name: `角色${nextIdx}·自定义合成`,
        gender: 'female',
        ethnicity: 'asian',
        age_range: '25-32岁',
        role_type: '主出镜达人',
        description: '虚拟合成成年电商展示达人，日常简约穿搭，自然手持展示商品。',
        prompt_preview: '',
        source_origin: 'none',
        sheet_rel_path: null,
        sheet_url: null,
        sheet_download_url: null,
        model_used: null,
        width: 0,
        height: 0,
        size_bytes: 0,
        enabled: true,
        updated_at: '',
      },
    ])
  }

  return (
    <section
      data-testid="vs-character-board-panel"
      className="bg-white border border-gray-200 rounded-xl p-4 space-y-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-gray-900">
            1B. 角色资料板（9:16 资产拆解 · 角色发现与 7 片段配置）
          </h3>
          <p
            data-testid="vs-character-compliance-note"
            className="text-[11px] text-amber-800 bg-amber-50 border border-amber-200 rounded px-2 py-0.5 mt-1 inline-block"
          >
            合规边界：仅使用自有授权角色参考或 AI 合成虚拟角色资料板，严禁提取或克隆未授权真人肖像。
          </p>
        </div>
        <span className="text-[11px] text-gray-500">
          已配置 {characters.length}/4 名角色
        </span>
      </div>

      <div className="flex flex-wrap items-center gap-2 text-xs">
        <button
          type="button"
          data-testid="vs-discover-chars-local-btn"
          disabled={disabled}
          onClick={() =>
            void runAction(async () => {
              const updated = await videoStudioApi.discoverCharacters(project.id, {
                use_ai: false,
              })
              onProjectUpdated(updated)
            }, '已从拆解/脚本提取虚拟角色槽位（本地规则）')
          }
          className="px-2.5 py-1.5 text-xs bg-indigo-50 text-indigo-700 border border-indigo-200 rounded-lg hover:bg-indigo-100 disabled:opacity-50"
        >
          从拆解/脚本发现角色
        </button>

        <select
          aria-label="角色发现 AI 模型"
          value={reviewModel}
          onChange={e => setReviewModel(e.target.value)}
          className="px-2 py-1.5 text-xs border border-gray-300 rounded-md bg-white"
        >
          <option value="">默认多模态模型</option>
          {reviewModels.map(id => (
            <option key={id} value={id}>
              {modelOptionLabel(
                id,
                catalog?.models.provider_names,
                catalog?.models.model_labels,
              )}
            </option>
          ))}
        </select>

        <button
          type="button"
          data-testid="vs-discover-chars-ai-btn"
          disabled={disabled}
          onClick={() =>
            void runAction(async () => {
              const updated = await videoStudioApi.discoverCharacters(project.id, {
                use_ai: true,
                model: reviewModel || undefined,
              })
              onProjectUpdated(updated)
            }, '已完成 AI 角色归并（最多 4 名）')
          }
          className="px-2.5 py-1.5 text-xs bg-white border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50 disabled:opacity-50"
        >
          AI 归并角色
        </button>

        <button
          type="button"
          data-testid="vs-add-char-btn"
          disabled={disabled || characters.length >= 4}
          onClick={addEmptyChar}
          className="px-2.5 py-1.5 text-xs bg-white border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50 disabled:opacity-50"
        >
          ＋ 新增角色槽位
        </button>

        <select
          aria-label="角色资料板生图模型"
          data-testid="vs-char-gen-model-select"
          value={genModel}
          onChange={e => setGenModel(e.target.value)}
          className="ml-auto px-2 py-1.5 text-xs border border-gray-300 rounded-md bg-white"
        >
          <option value="">默认生图模型</option>
          {genModels.map(id => (
            <option key={id} value={id}>
              {modelOptionLabel(
                id,
                catalog?.models.provider_names,
                catalog?.models.model_labels,
              )}
            </option>
          ))}
        </select>

        <button
          type="button"
          data-testid="vs-save-chars-btn"
          disabled={disabled}
          onClick={() =>
            void runAction(async () => {
              const updated = await videoStudioApi.saveCharacters(project.id, {
                discovery_notes: discoveryNotes,
                characters,
              })
              onProjectUpdated(updated)
            }, '已保存角色资料板配置')
          }
          className="px-3 py-1.5 text-xs font-medium bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 disabled:opacity-50"
        >
          保存角色配置
        </button>
      </div>

      {discoveryNotes && (
        <div className="text-[11px] text-gray-600 bg-gray-50 border border-gray-200 rounded px-2.5 py-1.5">
          <strong>归并说明：</strong>
          {discoveryNotes}
        </div>
      )}

      {characters.length === 0 ? (
        <div className="p-3 rounded-lg border border-dashed border-gray-300 text-center text-xs text-gray-400">
          当前未配置出镜角色（纯静物/手部展示可留空；如需统一人物形象请点击「从拆解/脚本发现角色」或「＋ 新增角色槽位」）。
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {characters.map((char, idx) => {
            const badge = originBadge(char.source_origin)
            return (
              <div
                key={char.char_id}
                data-testid={`vs-char-card-${char.char_id}`}
                className="p-3 rounded-lg border border-gray-200 bg-gray-50/70 space-y-2 text-xs"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2 min-w-0 flex-1">
                    <input
                      type="checkbox"
                      aria-label={`启用 ${char.name}`}
                      checked={char.enabled}
                      onChange={e => updateChar(idx, { enabled: e.target.checked })}
                    />
                    <input
                      type="text"
                      value={char.name}
                      onChange={e => updateChar(idx, { name: e.target.value })}
                      className="flex-1 min-w-0 px-2 py-1 text-xs font-semibold bg-white border border-gray-300 rounded"
                    />
                  </div>
                  <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${badge.cls}`}>
                    {badge.label}
                  </span>
                </div>

                <div className="grid grid-cols-3 gap-1.5 text-[11px]">
                  <select
                    aria-label={`${char.char_id} 性别`}
                    value={char.gender}
                    onChange={e =>
                      updateChar(idx, { gender: e.target.value as CharacterGender })
                    }
                    className="px-1.5 py-1 border border-gray-300 rounded bg-white"
                  >
                    {genders.map(g => (
                      <option key={g.id} value={g.id}>
                        {g.label}
                      </option>
                    ))}
                    <option value="unspecified">不限</option>
                  </select>
                  <select
                    aria-label={`${char.char_id} 族裔`}
                    value={char.ethnicity}
                    onChange={e =>
                      updateChar(idx, {
                        ethnicity: e.target.value as CharacterEthnicity,
                      })
                    }
                    className="px-1.5 py-1 border border-gray-300 rounded bg-white"
                  >
                    {ethnicities.map(eth => (
                      <option key={eth.id} value={eth.id}>
                        {eth.label}
                      </option>
                    ))}
                    <option value="unspecified">通用</option>
                  </select>
                  <input
                    type="text"
                    value={char.age_range}
                    onChange={e => updateChar(idx, { age_range: e.target.value })}
                    placeholder="年龄段"
                    className="px-1.5 py-1 border border-gray-300 rounded bg-white"
                  />
                </div>

                <textarea
                  rows={2}
                  value={char.description}
                  onChange={e => updateChar(idx, { description: e.target.value })}
                  placeholder="虚拟/合成角色外观、服饰与职责描述"
                  className="w-full px-2 py-1 text-[11px] border border-gray-300 rounded bg-white"
                />

                {char.sheet_url && (
                  <div className="flex items-start gap-2 bg-white p-2 rounded border border-gray-200">
                    <img
                      src={char.sheet_url}
                      alt={char.name}
                      className="w-16 h-28 object-contain rounded border border-gray-200 bg-gray-50 shrink-0"
                    />
                    <div className="text-[11px] text-gray-600 space-y-1 min-w-0">
                      <div>
                        9:16 角色资产板：{char.width}×{char.height}
                      </div>
                      {char.model_used && (
                        <div className="truncate">模型：{char.model_used}</div>
                      )}
                      {char.sheet_download_url && (
                        <a
                          href={char.sheet_download_url}
                          download
                          className="inline-block text-indigo-600 hover:underline"
                        >
                          下载资产板
                        </a>
                      )}
                    </div>
                  </div>
                )}

                <div className="flex flex-wrap items-center gap-1.5">
                  <input
                    ref={el => {
                      fileInputsRef.current[char.char_id] = el
                    }}
                    type="file"
                    data-testid={`vs-char-upload-input-${char.char_id}`}
                    accept="image/png,image/jpeg,image/webp"
                    onChange={e => {
                      const f = e.target.files?.[0]
                      e.target.value = ''
                      if (!f) return
                      void runAction(async () => {
                        const updated = await videoStudioApi.uploadCharacterSheet(
                          project.id,
                          char.char_id,
                          f,
                        )
                        onProjectUpdated(updated)
                      }, `已上传 ${char.name} 自有参考图`)
                    }}
                    className="hidden"
                  />
                  <button
                    type="button"
                    disabled={disabled}
                    onClick={() => fileInputsRef.current[char.char_id]?.click()}
                    className="px-2 py-1 text-[11px] bg-white border border-gray-300 rounded hover:bg-gray-100 disabled:opacity-50"
                  >
                    上传自有参考图
                  </button>
                  <button
                    type="button"
                    data-testid={`vs-char-autocomplete-btn-${char.char_id}`}
                    disabled={disabled}
                    onClick={() =>
                      void runAction(async () => {
                        const updated =
                          await videoStudioApi.autoCompleteCharacterSheet(
                            project.id,
                            char.char_id,
                            {
                              model: genModel || undefined,
                              gender: char.gender,
                              ethnicity: char.ethnicity,
                              description: char.description,
                            },
                          )
                        onProjectUpdated(updated)
                      }, `已生成 ${char.name} 合成 9:16 角色资料板`)
                    }
                    className="px-2 py-1 text-[11px] bg-indigo-50 text-indigo-700 border border-indigo-200 rounded hover:bg-indigo-100 disabled:opacity-50"
                  >
                    AI 合成 9:16 资料板
                  </button>
                  <button
                    type="button"
                    disabled={disabled}
                    onClick={() => {
                      const existsOnServer = (board?.characters ?? []).some(
                        c => c.char_id === char.char_id,
                      )
                      if (!existsOnServer) {
                        setCharacters(prev =>
                          prev.filter(c => c.char_id !== char.char_id),
                        )
                        return
                      }
                      void runAction(async () => {
                        const updated = await videoStudioApi.deleteCharacter(
                          project.id,
                          char.char_id,
                        )
                        onProjectUpdated(updated)
                      }, `已移除角色 ${char.name}`)
                    }}
                    className="ml-auto text-[11px] text-rose-600 hover:underline"
                  >
                    移除
                  </button>
                </div>

                <div className="flex items-center gap-1.5">
                  <input
                    type="text"
                    value={localPaths[char.char_id] ?? ''}
                    onChange={e =>
                      setLocalPaths(prev => ({
                        ...prev,
                        [char.char_id]: e.target.value,
                      }))
                    }
                    placeholder="或输入安全路径自有角色图 (如 stores/tb/char.png)"
                    className="flex-1 px-2 py-1 text-[11px] border border-gray-300 rounded bg-white"
                  />
                  <button
                    type="button"
                    disabled={disabled || !(localPaths[char.char_id] ?? '').trim()}
                    onClick={() => {
                      const p = (localPaths[char.char_id] ?? '').trim()
                      if (!p) return
                      void runAction(async () => {
                        const updated =
                          await videoStudioApi.addLocalCharacterSheet(
                            project.id,
                            char.char_id,
                            p,
                          )
                        onProjectUpdated(updated)
                      }, `已从安全路径导入 ${char.name} 参考图`)
                    }}
                    className="px-2 py-1 text-[11px] border border-gray-300 rounded bg-white hover:bg-gray-50 disabled:opacity-50"
                  >
                    路径导入
                  </button>
                </div>

                {char.prompt_preview && (
                  <details className="text-[10px] text-gray-500">
                    <summary className="cursor-pointer select-none">
                      查看 9:16 资产板完整提示词 (含 7 片段与双层网格指令)
                    </summary>
                    <pre className="mt-1 p-2 bg-white border border-gray-200 rounded whitespace-pre-wrap max-h-36 overflow-y-auto">
                      {char.prompt_preview}
                    </pre>
                  </details>
                )}
              </div>
            )
          })}
        </div>
      )}
    </section>
  )
}
