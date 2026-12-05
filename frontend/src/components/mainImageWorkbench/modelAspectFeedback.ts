import type { TFunction } from 'i18next'
import { checkImageModelAspect } from '../../constants/modelImageSizes'

export function modelAspectFeedback(t: TFunction, model: string | undefined, aspect: string) {
  const result = checkImageModelAspect(model, aspect)
  if (result.state === 'unknown') return { blocked: false, text: t('imageSizes.unknown', '本地没有该模型的规格表，{{aspect}} 比例由服务端校验。', { aspect }) }
  if (result.state === 'video') return { blocked: true, text: t('imageSizes.video', '「{{model}}」是视频模型，不能生成图片，请更换生图模型。', { model }) }
  if (result.state === 'unsupportedTier') return { blocked: true, text: t('imageSizes.unsupportedTier',
    '「{{model}}」的分辨率档位不在规格表中。请更换生图模型，可用档位：{{available}}。', { model, available: result.resolutions.join('、') }) }
  if (result.state === 'unsupported') return { blocked: true, text: t('imageSizes.unsupported',
    '「{{model}}」的规格表未列出 {{aspect}}，请更换生图模型或选择可用比例：{{available}}。', { model, aspect, available: result.aspects.join('、') }) }
  return { blocked: false, text: t('imageSizes.supported',
    '{{aspect}} 模型参考尺寸：{{width}}×{{height}}。请求按比例提交，实际像素由服务端决定。',
    { aspect, width: result.size.width, height: result.size.height }) }
}
