import type { TFunction } from 'i18next'

export const sceneAssetsZh = {
  merchant: '仅用于商家自制商品场景素材，不是消费者评价、客服记录或购买见证。',
  burst: '同场景连拍（首图 + 4 个镜头）',
  burstHint: '普通网关以首图和商品图为参考，依次生成四个新镜头；不是同会话。',
  burstConfirm: '确认开始同场景连拍？{{groups}} 组 × 5 次 = {{calls}} 次生图。首图生成后以它为参考再发 4 次；缺少场景反推时另计，网关错误重试也可能增加请求。',
  folder: '选择本地文件夹',
  folderEmpty: '文件夹内没有受支持的图片。',
  folderResult: '目录已导入：新建 {{created}}，复用 {{reused}}。未触发生图。',
  output: 'ZIP 内的输出目录',
  keep: '保留子文件夹层级',
  export: '下载已确认的目录素材 ZIP',
  outputHint: '仅导出人工确认的结果。此处只命名 ZIP 内的目录。浏览器支持时可选择保存位置，否则走默认下载。',
  tags: '快捷提示词',
  set: '整套组合展示',
  flat: '多件平铺展开',
  handheld: '手持质感特写',
  overview: '主图与细节搭配',
}

export const sceneAssetsEn: typeof sceneAssetsZh = {
  merchant: 'For merchant-created product scenes only, not customer reviews, support chats or purchase testimonials.',
  burst: 'Same-scene burst (first image + 4 shots)',
  burstHint: 'The gateway uses the first output and the product images as references for four new shots. This is not a shared conversation.',
  burstConfirm: 'Start the same-scene burst? {{groups}} groups × 5 calls = {{calls}} image generations. The first output is reused in 4 follow-up calls. Scene analysis, if needed, and gateway retries are additional.',
  folder: 'Choose a local folder',
  folderEmpty: 'There are no supported images in this folder.',
  folderResult: 'Folder imported: {{created}} new, {{reused}} reused. No images were generated.',
  output: 'Output directory inside the ZIP',
  keep: 'Keep subfolder structure',
  export: 'Download approved folder assets (ZIP)',
  outputHint: 'Only manually approved assets are exported. This field names a folder inside the ZIP. Choose a save location when your browser supports it; otherwise use the default download.',
  tags: 'Quick prompts',
  set: 'Show the complete set',
  flat: 'Arrange items in a flat lay',
  handheld: 'Handheld texture close-up',
  overview: 'Pair the overview with detail shots',
}

export function confirmBurst(t: TFunction, copy: typeof sceneAssetsZh, groups: number) {
  return window.confirm(t('buyerShow.sceneAssets.burstConfirm', {
    defaultValue: copy.burstConfirm, groups, calls: groups * 5,
  }))
}
