import { useState } from 'react'
import { useTranslation } from 'react-i18next'

export function ImagePreview({ url, label, thumbnail = false }: {
  url: string; label: string; thumbnail?: boolean
}) {
  const { t } = useTranslation()
  const [failed, setFailed] = useState('')
  return failed === url ? (
    <span className="flex aspect-square items-center justify-center p-4 text-center text-xs text-gray-500">
      {thumbnail
        ? t('imageLibrary.thumbnailUnavailable', '缩略图不可用，文件可能缺失、损坏或未安装 Pillow')
        : t('imageLibrary.imageUnavailable', '图片文件不可用')}
    </span>
  ) : (
    <img src={url} alt={label} width={thumbnail ? 320 : undefined} height={thumbnail ? 320 : undefined}
      loading={thumbnail ? 'lazy' : 'eager'} decoding="async"
      onError={() => setFailed(url)}
      className={thumbnail ? 'aspect-square w-full object-contain' : 'max-h-[60vh] w-full object-contain'} />
  )
}
