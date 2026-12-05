import { api, AUTH_EXPIRED_EVENT } from './api'
import { LONG_TIMEOUT_MS } from './lib/requestDeadline'
import type {
  AcousticAnalysisResult,
  AspectRatio,
  BatchImageItem,
  BatchLastAssetsResponse,
  BatchPublicJob,
  BatchStartOptions,
  CharacterEthnicity,
  CharacterFragmentsCatalog,
  CharacterGender,
  CharacterProfile,
  MarketingStrategyItem,
  MediaMetadata,
  MuseQualityReport,
  MuseRatio,
  MuseReferenceOption,
  MuseReferenceSelection,
  MuseWorkflowState,
  PromptMode,
  RecoveryScanResponse,
  Stage6TemplateState,
  StoryboardShot,
  StudioCatalog,
  VideoApiModelsResponse,
  VideoApiSettings,
  VideoProject,
  VideoComposeMode,
  VideoResolution,
  VideoVersion,
  VideoWritebackStatusResponse,
} from './videoStudioTypes'

const ROOT = '/api/video-studio'

async function postFormData<T>(
  url: string,
  form: FormData,
  fallbackMessage: string,
): Promise<T> {
  const r = await fetch(url, {
    method: 'POST',
    body: form,
    credentials: 'include',
  })
  if (r.status === 401) {
    window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT))
    throw new Error('unauthorized')
  }
  if (!r.ok) {
    const err = await r.json().catch(() => ({}))
    const detail = err?.detail
    const msg =
      typeof detail === 'string'
        ? detail
        : detail?.message || `${fallbackMessage} (${r.status})`
    const e = new Error(msg) as Error & { detail?: unknown; status?: number }
    e.detail = detail
    e.status = r.status
    throw e
  }
  return r.json() as Promise<T>
}

export interface ParsedVideoStudioError {
  code: string | null
  message: string
  humanRequired: boolean
  punishUrl: string | null
  challengeActionUrl: string | null
}

export function parseVideoStudioError(err: unknown): ParsedVideoStudioError {
  if (err && typeof err === 'object') {
    const detail = (err as { detail?: unknown }).detail
    if (typeof detail === 'string' && detail.trim()) {
      return {
        code: null,
        message: detail.trim(),
        humanRequired: false,
        punishUrl: null,
        challengeActionUrl: null,
      }
    }
    if (detail && typeof detail === 'object') {
      const d = detail as Record<string, unknown>
      const code = typeof d.code === 'string' && d.code.trim() ? d.code.trim() : null
      const msg =
        typeof d.message === 'string' && d.message.trim()
          ? d.message.trim()
          : err instanceof Error
            ? err.message
            : String(err)
      const humanRequired =
        d.human_required === true || code === 'HUMAN_REQUIRED' || code === 'human_required'
      const punishUrl = typeof d.punish_url === 'string' && d.punish_url.trim() ? d.punish_url.trim() : null
      const challengeActionUrl =
        typeof d.challenge_action_url === 'string' && d.challenge_action_url.trim()
          ? d.challenge_action_url.trim()
          : null
      return { code, message: msg, humanRequired, punishUrl, challengeActionUrl }
    }
  }
  return {
    code: null,
    message: err instanceof Error ? err.message : String(err),
    humanRequired: false,
    punishUrl: null,
    challengeActionUrl: null,
  }
}

export function formatVideoStudioError(err: unknown): string {
  const parsed = parseVideoStudioError(err)
  return parsed.code ? `[${parsed.code}] ${parsed.message}` : parsed.message
}

export const videoStudioApi = {
  getCatalog: (refreshModels = false): Promise<StudioCatalog> =>
    api.get(`${ROOT}/catalog${refreshModels ? '?refresh_models=true' : ''}`),

  recommendStrategies: (body: {
    product_name: string
    selling_points?: string[]
    pain_points?: string[]
    video_style?: string
  }): Promise<{ strategies: MarketingStrategyItem[] }> =>
    api.post(`${ROOT}/recommend-strategies`, body),

  probeMedia: (path: string): Promise<MediaMetadata> =>
    api.post(`${ROOT}/media/probe`, { path }),

  scanRecovery: (storeId?: string): Promise<RecoveryScanResponse> =>
    api.post(
      `${ROOT}/recovery/scan${storeId ? `?store_id=${encodeURIComponent(storeId)}` : ''}`,
      {},
    ),

  listProjects: (params?: {
    store_id?: string
    item_id?: string
    unfinished_only?: boolean
  }): Promise<VideoProject[]> => {
    const qs = new URLSearchParams()
    if (params?.store_id) qs.set('store_id', params.store_id)
    if (params?.item_id) qs.set('item_id', params.item_id)
    if (params?.unfinished_only) qs.set('unfinished_only', 'true')
    const suffix = qs.toString()
    return api.get(`${ROOT}/projects${suffix ? `?${suffix}` : ''}`)
  },

  createProject: (body: {
    title: string
    product_name?: string
    store_id?: string | null
    item_id?: string | null
    selling_points?: string[]
    pain_points?: string[]
    aspect_ratio?: AspectRatio
    resolution?: VideoResolution
    style?: string
    strategy_id?: string
    preset_slot_id?: string
    prompt_mode?: PromptMode
    creative_prompt_key?: string
    has_spoken_line?: boolean
  }): Promise<VideoProject> => api.post(`${ROOT}/projects`, body),

  createProjectFromItem: (body: {
    store_id?: string | null
    item_id: string
    title?: string
    reuse_existing?: boolean
    product_name?: string
    selling_points?: string[]
    pain_points?: string[]
    aspect_ratio?: AspectRatio
    resolution?: VideoResolution
    style?: string
    strategy_id?: string
    preset_slot_id?: string
    prompt_mode?: PromptMode
    has_spoken_line?: boolean
  }): Promise<VideoProject> => api.post(`${ROOT}/projects/from-item`, body),

  getProject: (projectId: string): Promise<VideoProject> =>
    api.get(`${ROOT}/projects/${encodeURIComponent(projectId)}`),

  deleteProject: (projectId: string): Promise<{ deleted: boolean }> =>
    api.del(`${ROOT}/projects/${encodeURIComponent(projectId)}`),

  uploadAsset: (projectId: string, file: File): Promise<VideoProject> => {
    const form = new FormData()
    form.append('file', file)
    return postFormData<VideoProject>(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/assets/upload`,
      form,
      '上传失败',
    )
  },

  addLocalAsset: (projectId: string, path: string): Promise<VideoProject> =>
    api.post(`${ROOT}/projects/${encodeURIComponent(projectId)}/assets/local`, {
      path,
    }),

  deleteAsset: (projectId: string, assetId: string): Promise<VideoProject> =>
    api.del(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/assets/${encodeURIComponent(assetId)}`,
    ),

  confirmImages: (
    projectId: string,
    body?: { asset_ids?: string[]; note?: string },
  ): Promise<VideoProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/confirm-images`,
      body ?? {},
    ),

  generateScript: (
    projectId: string,
    body?: {
      model?: string
      strategy_id?: string
      preset_slot_id?: string
      style?: string
      prompt_mode?: PromptMode
      creative_prompt_key?: string
      has_spoken_line?: boolean
      aspect_ratio?: AspectRatio
      selling_points?: string[]
      pain_points?: string[]
      extra_instructions?: string
      repair_max_rounds?: number
      force_recreate?: boolean
    },
  ): Promise<VideoProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/script/generate`,
      body ?? {},
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  updateScript: (
    projectId: string,
    body: {
      summary: string
      voiceover_script: string
      shots: StoryboardShot[]
    },
  ): Promise<VideoProject> =>
    api.put(`${ROOT}/projects/${encodeURIComponent(projectId)}/script`, body),

  confirmScript: (
    projectId: string,
    body?: { note?: string },
  ): Promise<VideoProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/confirm-script`,
      body ?? {},
    ),

  generateTts: (
    projectId: string,
    body: { voice: string; rate?: string; force_recreate?: boolean },
  ): Promise<VideoProject> =>
    api.post(`${ROOT}/projects/${encodeURIComponent(projectId)}/tts`, body, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),

  composeVideo: (
    projectId: string,
    body: {
      aspect_ratio?: AspectRatio
      resolution?: VideoResolution
      fps?: number
      mode?: VideoComposeMode
      include_audio?: boolean
      force_recreate?: boolean
    },
  ): Promise<VideoProject> =>
    api.post(`${ROOT}/projects/${encodeURIComponent(projectId)}/compose`, body, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),

  submitStage7: (
    projectId: string,
    body: {
      model: string
      ratio: string
      duration: string
    },
  ): Promise<{
    task_id: string
    status: string
    model?: string
    ratio?: string
    duration?: string
  }> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/stage7/submit`,
      body,
    ),

  getVideoApiSettings: (): Promise<VideoApiSettings> =>
    api.get(`${ROOT}/video-api/settings`),

  saveVideoApiSettings: (
    body: Record<string, unknown>,
  ): Promise<VideoApiSettings> =>
    api.put(`${ROOT}/video-api/settings`, body),

  getVideoApiModels: (): Promise<VideoApiModelsResponse> =>
    api.get(`${ROOT}/video-api/models`),

  listVideoVersions: (projectId: string): Promise<VideoVersion[]> =>
    api.get(`${ROOT}/projects/${encodeURIComponent(projectId)}/stage7`),

  selectVideoVersion: (projectId: string, taskId: string): Promise<VideoProject> =>
    api.post(`${ROOT}/projects/${encodeURIComponent(projectId)}/stage7/${encodeURIComponent(taskId)}/select`, {}),

  getStage7Status: (
    projectId: string,
    taskId: string,
  ): Promise<{ task_id: string; status: string; message?: string; rel_path?: string }> =>
    api.get(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/stage7/${encodeURIComponent(taskId)}`,
    ),

  probeProjectVideo: (projectId: string): Promise<MediaMetadata> =>
    api.post(`${ROOT}/projects/${encodeURIComponent(projectId)}/probe`, {}),

  openDraftFolder: (projectId: string): Promise<{ opened: boolean }> =>
    api.post(`${ROOT}/projects/${encodeURIComponent(projectId)}/draft/open`, {}),

  createDraft: (
    projectId: string,
    body: {
      draft_name?: string
      mode?: 'auto' | 'seedance' | 'muse'
      export_zip?: boolean
      install_into_editor?: boolean
      allow_replace?: boolean
      force_recreate?: boolean
    },
  ): Promise<VideoProject> =>
    api.post(`${ROOT}/projects/${encodeURIComponent(projectId)}/draft`, body, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),

  confirmOutput: (
    projectId: string,
    body: { confirm_video?: boolean; confirm_draft?: boolean; note?: string },
  ): Promise<VideoProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/confirm-output`,
      body,
    ),

  claimProject: (projectId: string, step?: string): Promise<VideoProject> =>
    api.post(`${ROOT}/projects/${encodeURIComponent(projectId)}/claim`, {
      step: step ?? '',
    }),

  getWritebackStatus: (
    projectId: string,
    museGroupId?: string,
  ): Promise<VideoWritebackStatusResponse> => {
    const qs = museGroupId ? `?muse_group_id=${encodeURIComponent(museGroupId)}` : ''
    return api.get(`${ROOT}/projects/${encodeURIComponent(projectId)}/writeback${qs}`)
  },

  publishToQianniu: (
    projectId: string,
    body: {
      upload_channel?: 'page' | 'direct'
      store_id?: string | null
      item_id?: string | null
      muse_group_id?: string | null
    },
  ): Promise<VideoWritebackStatusResponse> =>
    api.post(`${ROOT}/projects/${encodeURIComponent(projectId)}/writeback`, body, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),

  getBatchCurrent: (): Promise<BatchPublicJob | null> =>
    api.get(`${ROOT}/batch/current`),

  startBatch: (body: BatchStartOptions): Promise<BatchPublicJob> =>
    api.post(`${ROOT}/batch/start`, body, { timeoutMs: LONG_TIMEOUT_MS }),

  stopBatch: (): Promise<BatchPublicJob> =>
    api.post(`${ROOT}/batch/stop`, {}),

  resumeBatch: (): Promise<BatchPublicJob> =>
    api.post(`${ROOT}/batch/resume`, {}),

  retryBatchFailed: (itemIndex?: number): Promise<BatchPublicJob> =>
    api.post(
      `${ROOT}/batch/retry-failed${itemIndex !== undefined ? `?item_index=${itemIndex}` : ''}`,
      {},
    ),

  getBatchLastAssets: (): Promise<BatchLastAssetsResponse> =>
    api.get(`${ROOT}/batch/last-assets`),

  buildGridPrompt: (
    projectId: string,
    body?: {
      requirements?: string
      aspect_ratio?: AspectRatio
      asset_ids?: string[]
      include_characters?: boolean
    },
  ): Promise<VideoProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/stage4/grid/prompt`,
      body ?? {},
    ),

  saveGridPrompt: (
    projectId: string,
    body: {
      requirements: string
      prompt: string
      aspect_ratio?: AspectRatio
      include_characters?: boolean
    },
  ): Promise<VideoProject> =>
    api.put(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/stage4/grid/prompt`,
      body,
    ),

  generateGridImage: (
    projectId: string,
    body?: {
      mode?: 'ai' | 'local_collage'
      model?: string
      aspect_ratio?: AspectRatio
      requirements?: string
      prompt?: string
      asset_ids?: string[]
      include_characters?: boolean
    },
  ): Promise<VideoProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/stage4/grid/generate`,
      body ?? {},
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  getCharacterFragments: (): Promise<CharacterFragmentsCatalog> =>
    api.get(`${ROOT}/characters/fragments`),

  discoverCharacters: (
    projectId: string,
    body?: { use_ai?: boolean; model?: string },
  ): Promise<VideoProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/characters/discover`,
      body ?? {},
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  saveCharacters: (
    projectId: string,
    body: { discovery_notes: string; characters: CharacterProfile[] },
  ): Promise<VideoProject> =>
    api.put(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/characters`,
      body,
    ),

  uploadCharacterSheet: (
    projectId: string,
    charId: string,
    file: File,
  ): Promise<VideoProject> => {
    const form = new FormData()
    form.append('file', file)
    return postFormData<VideoProject>(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/characters/${encodeURIComponent(charId)}/upload`,
      form,
      '角色参考图上传失败',
    )
  },

  addLocalCharacterSheet: (
    projectId: string,
    charId: string,
    path: string,
  ): Promise<VideoProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/characters/${encodeURIComponent(charId)}/local`,
      { path },
    ),

  autoCompleteCharacterSheet: (
    projectId: string,
    charId: string,
    body?: {
      model?: string
      custom_prompt?: string
      gender?: CharacterGender
      ethnicity?: CharacterEthnicity
      description?: string
    },
  ): Promise<VideoProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/characters/${encodeURIComponent(charId)}/auto-complete`,
      body ?? {},
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  deleteCharacter: (projectId: string, charId: string): Promise<VideoProject> =>
    api.del(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/characters/${encodeURIComponent(charId)}`,
    ),

  generateStage6Template: (
    projectId: string,
    body?: {
      target_model?: string
      constraints?: string[]
      use_ai?: boolean
      model?: string
    },
  ): Promise<VideoProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/stage6/template`,
      body ?? {},
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  saveStage6Template: (
    projectId: string,
    body: {
      target_model?: string
      constraints: string[]
      ten_section_prompt?: string
    },
  ): Promise<VideoProject> =>
    api.put(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/stage6/template`,
      body,
    ),

  exportStage6Markdown: (
    projectId: string,
  ): Promise<{
    project_id: string
    filename: string
    markdown: string
    template: Stage6TemplateState
  }> =>
    api.get(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/stage6/export`,
    ),

  uploadBatchImages: (files: File[]): Promise<{ images: BatchImageItem[] }> => {
    const form = new FormData()
    for (const f of files) {
      form.append('files', f)
    }
    return postFormData<{ images: BatchImageItem[] }>(
      `${ROOT}/batch/images/upload`,
      form,
      '批量图片上传失败',
    )
  },

  addLocalBatchImage: (path: string): Promise<BatchImageItem> =>
    api.post(`${ROOT}/batch/images/local`, { path }),

  analyzeAcousticPath: (body: {
    path: string
    project_id?: string
    srt_text?: string
    slice_seconds?: number
  }): Promise<AcousticAnalysisResult> =>
    api.post(`${ROOT}/acoustic/analyze`, body, { timeoutMs: LONG_TIMEOUT_MS }),

  analyzeAcousticUpload: (
    file: File,
    opts?: { srt_text?: string; project_id?: string; slice_seconds?: number },
  ): Promise<AcousticAnalysisResult> => {
    const form = new FormData()
    form.append('file', file)
    if (opts?.srt_text) form.append('srt_text', opts.srt_text)
    if (opts?.project_id) form.append('project_id', opts.project_id)
    if (opts?.slice_seconds !== undefined) {
      form.append('slice_seconds', String(opts.slice_seconds))
    }
    return postFormData<AcousticAnalysisResult>(
      `${ROOT}/acoustic/upload`,
      form,
      '声学分析上传失败',
    )
  },

  analyzeProjectAcoustic: (
    projectId: string,
    body?: { source?: 'auto' | 'tts' | 'video'; slice_seconds?: number },
  ): Promise<AcousticAnalysisResult> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/acoustic/analyze`,
      body ?? {},
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  importMuseGroup: (
    projectId: string,
    opts: { video: File; srt?: File | null; group_id?: string },
  ): Promise<VideoProject> => {
    const form = new FormData()
    form.append('video', opts.video)
    if (opts.srt) form.append('srt', opts.srt)
    if (opts.group_id) form.append('group_id', opts.group_id)
    return postFormData<VideoProject>(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/muse/import`,
      form,
      '导入 Muse 分组产物失败',
    )
  },

  importMuseGroupLocal: (
    projectId: string,
    body: { video_path: string; srt_path?: string; group_id?: string },
  ): Promise<VideoProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/muse/import-local`,
      body,
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  getMuseState: (projectId: string): Promise<MuseWorkflowState> =>
    api.get(`/api/projects/${encodeURIComponent(projectId)}/stage7/muse`),

  updateMuseConfig: (
    projectId: string,
    body: { ratio: MuseRatio },
  ): Promise<MuseWorkflowState> =>
    api.put(`/api/projects/${encodeURIComponent(projectId)}/stage7/muse/config`, body),

  generateMuseSegment: (
    projectId: string,
    index: 1 | 2 | 3,
  ): Promise<MuseWorkflowState> =>
    api.post(
      `/api/projects/${encodeURIComponent(projectId)}/stage7/muse/segments/${index}/generate`,
    ),

  generateMuseAll: (
    projectId: string,
    body?: { fresh?: boolean },
  ): Promise<MuseWorkflowState> =>
    api.post(
      `/api/projects/${encodeURIComponent(projectId)}/stage7/muse/generate-all`,
      { fresh: Boolean(body?.fresh) },
    ),

  synthesizeMuse: (projectId: string): Promise<MuseWorkflowState> =>
    api.post(
      `/api/projects/${encodeURIComponent(projectId)}/stage7/muse/synthesize`,
      undefined,
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  getMuseSegmentVideoUrl: (
    projectId: string,
    index: 1 | 2 | 3,
    manual = false,
  ): string =>
    `/api/projects/${encodeURIComponent(projectId)}/stage7/muse/segments/${index}/video${manual ? '?manual=true' : ''}`,

  getMuseMergedVideoUrl: (projectId: string): string =>
    `/api/projects/${encodeURIComponent(projectId)}/stage7/muse/merged-video`,

  getMuseSubtitles: (projectId: string): Promise<{ content: string }> =>
    api.get(`/api/projects/${encodeURIComponent(projectId)}/stage7/muse/subtitles`),

  getMuseQualityReport: (projectId: string): Promise<MuseQualityReport> =>
    api.get(`/api/projects/${encodeURIComponent(projectId)}/stage7/muse/quality-report`),

  museReferences: (projectId: string): Promise<MuseReferenceOption[]> =>
    api.get(`/api/projects/${encodeURIComponent(projectId)}/stage7/muse/references`),

  generateMuseFrame: (projectId: string, ratio: MuseRatio, index: number, replace = false): Promise<MuseReferenceOption[]> =>
    api.post(`/api/projects/${encodeURIComponent(projectId)}/stage7/muse/storyboard/generate`, { ratio, index, replace }, { timeoutMs: LONG_TIMEOUT_MS }),

  updateMuseSegmentImages: (
    projectId: string,
    index: 1 | 2 | 3,
    body: MuseReferenceSelection,
  ): Promise<MuseWorkflowState> =>
    api.put(
      `/api/projects/${encodeURIComponent(projectId)}/stage7/muse/segments/${index}/images`,
      body,
    ),

  uploadMuseSegmentImage: (
    projectId: string,
    index: 1 | 2 | 3,
    file: File,
  ): Promise<MuseWorkflowState> => {
    const form = new FormData()
    form.append('image', file)
    return postFormData<MuseWorkflowState>(
      `/api/projects/${encodeURIComponent(projectId)}/stage7/muse/segments/${index}/images/upload`,
      form,
      'Muse 参考图上传失败',
    )
  },
}
