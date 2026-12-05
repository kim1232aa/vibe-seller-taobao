import type { MaterialPresetContext } from '../../materialCenterApi'
import type { MaterialTypeKey } from '../../materialCenterTypes'

export interface MaterialCreativeState {
  presetSlotId: string
  presetContext: MaterialPresetContext
  textMode: 'none' | 'overlay'
  overlayTitle: string
  overlaySubtitle: string
  overlayTags: string
}

const SKU_WHITE_PRESET = 'sku_01'

export function buildSceneGenerationOptions(
  mt: MaterialTypeKey, state: MaterialCreativeState,
) {
  const skuWhite = mt === 'white_bg' && state.presetSlotId === SKU_WHITE_PRESET
  if (mt !== 'scene' && !skuWhite) return {}
  const textBlocks = !skuWhite && state.textMode === 'overlay'
    ? [
        ...(state.overlayTitle.trim() ? [{ type: 'title' as const, text: state.overlayTitle.trim() }] : []),
        ...(state.overlaySubtitle.trim() ? [{ type: 'subtitle' as const, text: state.overlaySubtitle.trim() }] : []),
        ...(state.overlayTags.trim() ? [{ type: 'tags' as const, text: state.overlayTags.trim() }] : []),
      ]
    : []
  const overrides = Object.entries(state.presetContext).flatMap(([key, raw]): [string, string][] => {
    const value = raw.trim()
    return value ? [[key, value]] : []
  })
  return {
    preset_slot_id: state.presetSlotId || undefined,
    preset_context: state.presetSlotId && overrides.length ? Object.fromEntries(overrides) : undefined,
    ...(skuWhite ? {} : {
      text_mode: state.textMode,
      text_blocks: textBlocks.length > 0 ? textBlocks : undefined,
    }),
  }
}
