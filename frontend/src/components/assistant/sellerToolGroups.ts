export const sellerToolGroups = [
  { id: 'creative', tools: ['main-image', 'material', 'library', 'media-space', 'video', 'detail', 'buyershow', 'free'] },
  { id: 'operations', tools: ['items', 'listing', 'collect-catalog', 'marketing', 'peers', 'prices', 'collect', 'skills'] },
] as const

export function sellerToolName(tool: string) {
  return `sellerTools.tools.${tool === 'redraw' ? 'library' : tool}`
}
