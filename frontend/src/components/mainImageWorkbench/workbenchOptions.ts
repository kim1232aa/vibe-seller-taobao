export function modelOptionLabel(
  id: string,
  providerNames?: Record<string, string>,
  modelLabels?: Record<string, string>,
): string {
  const mapped = modelLabels?.[id]
  if (mapped) return mapped
  const i = id.indexOf(':')
  if (i <= 0 || id.slice(0, i).includes('/')) return `Magpie / ${id}`
  const provider = id.slice(0, i)
  const name = providerNames?.[provider] ?? (
    provider === 'birdsun' ? 'Birdsun' : provider === 'nano' ? 'Nano Banana' : provider
  )
  return `${name} / ${id.slice(i + 1)}`
}

/** Data-driven review picker rows from server-discovered review model ids. */
export function reviewModelOptions(
  ids?: ReadonlyArray<string>,
  providerNames?: Record<string, string>,
  modelLabels?: Record<string, string>,
): ReadonlyArray<{ value: string; label: string }> {
  if (!ids || ids.length === 0) return []
  return ids.map(id => ({
    value: id,
    label: modelOptionLabel(id, providerNames, modelLabels),
  }))
}
