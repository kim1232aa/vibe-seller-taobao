import type { DetailModelCapability } from './types'

export interface DetailResolutionOption {
  value: string
  label: string
}

export interface DetailAspectOption {
  value: string
  label: string
  width?: number
  height?: number
}

export interface DetailSizingContext {
  resolutions: DetailResolutionOption[]
  getAspectOptions: (resolution: string) => DetailAspectOption[]
  clamp: (resolution: string | undefined, aspect: string | undefined) => {
    resolution: string
    aspect_ratio: string
  }
}

export function getDetailModelSizing(capability: DetailModelCapability | undefined): DetailSizingContext {
  const rows = capability?.resolutions ?? []
  return {
    resolutions: rows.map(({ value, label }) => ({ value, label })),
    getAspectOptions: resolution => {
      const row = rows.find(option => option.value === resolution)
      return row?.aspects.map(aspect => {
        const pixels = row.pixels?.[aspect]
        return {
          value: aspect,
          label: pixels ? `${aspect}（${pixels[0]}×${pixels[1]}）` : aspect,
          width: pixels?.[0],
          height: pixels?.[1],
        }
      }) ?? []
    },
    clamp: (resolution, aspect) => {
      const cleanResolution = resolution?.trim()
      const tier = cleanResolution?.toLowerCase() === 'rec' ? 'rec' : cleanResolution?.toUpperCase()
      const row = rows.find(option => option.value === tier)
        ?? rows.find(option => option.value === capability?.default_resolution)
        ?? rows[0]
      const cleanAspect = aspect?.trim()
      if (!row) return { resolution: resolution ?? '', aspect_ratio: aspect ?? '' }
      return {
        resolution: row.value,
        aspect_ratio: cleanAspect && row.aspects.includes(cleanAspect)
          ? cleanAspect
          : row.default_aspect,
      }
    },
  }
}
