export const detailCompositionZh = {
  title: '详情组合与切片导出',
  prefix: '前缀图',
  long: '长图正文（可选）',
  suffix: '后缀图',
  detach: '从组合移除',
  hint: '顺序：前缀 → 正文 → 后缀。上传长图会替代本次组合中的生成槽位。仅已确认切片则只组合人工通过的生成槽位。',
  height: '每片最大高度（px）',
  download: '下载组合切片 ZIP',
  downloadApproved: '仅已确认切片 ZIP',
}

export const detailCompositionEn: typeof detailCompositionZh = {
  title: 'Detail composition and slices',
  prefix: 'Header image',
  long: 'Long body image (optional)',
  suffix: 'Footer image',
  detach: 'Remove from composition',
  hint: 'Header → body → footer. An uploaded long image replaces generated slots in the composition. Approved-only slices use manually approved generated slots only.',
  height: 'Maximum slice height (px)',
  download: 'Download composition slices (ZIP)',
  downloadApproved: 'Approved slices only (ZIP)',
}
