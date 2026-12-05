"""Local 3:4 image preparation without platform I/O."""

from dataclasses import dataclass
from io import BytesIO

try:
    from PIL import Image, ImageOps, UnidentifiedImageError
except ImportError:
    Image = None

from app.merchant_media import MediaError

MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_PIXELS = 24_000_000
MAX_OUTPUT_WIDTH = 3000


@dataclass(frozen=True)
class CroppedImage:
    content: bytes
    width: int
    height: int
    media_type: str
    filename: str


def local_crop_available() -> bool:
    return Image is not None


def crop_image(data: bytes, output_width: int | None = None) -> CroppedImage:
    if Image is None:
        raise MediaError('crop_unavailable', '缺少 Pillow，无法本地裁切。', 503)
    if not data:
        raise MediaError(
            'crop_invalid', '请选择 JPG、PNG 或 WebP 静态图片。', 422
        )
    if len(data) > MAX_IMAGE_BYTES:
        raise MediaError('crop_too_large', '图片文件超过 20 MiB。', 413)
    if output_width is not None and (
        not 3 <= output_width <= MAX_OUTPUT_WIDTH or output_width % 3
    ):
        raise MediaError(
            'crop_width', '输出宽度须为 3–3000 内的 3 的倍数。', 422
        )
    try:
        with Image.open(BytesIO(data), formats=['JPEG', 'PNG', 'WEBP']) as raw:
            if raw.width * raw.height > MAX_IMAGE_PIXELS:
                raise MediaError(
                    'crop_too_large', '图片超过 2400 万像素。', 413
                )
            if getattr(raw, 'n_frames', 1) != 1:
                raise MediaError('crop_animated', '只支持静态图片。', 422)
            img = ImageOps.exif_transpose(raw)
        units = min(img.width // 3, img.height // 4)
        if units < 1 or (output_width is not None and output_width > units * 3):
            raise MediaError(
                'crop_dimensions', '原图尺寸不足；裁切不会放大。', 422
            )
        width = output_width or min(units * 3, MAX_OUTPUT_WIDTH)
        height = width * 4 // 3
        crop_width, crop_height = units * 3, units * 4
        left, top = (
            (img.width - crop_width) // 2,
            (img.height - crop_height) // 2,
        )
        preserve_alpha = 'A' in img.getbands() or 'transparency' in img.info
        mode = 'RGBA' if preserve_alpha else 'RGB'
        result = img.crop((left, top, left + crop_width, top + crop_height))
        result = result.convert(mode)
        if result.size != (width, height):
            result = result.resize((width, height), Image.Resampling.LANCZOS)
        result.info.clear()
        output = BytesIO()
        if preserve_alpha:
            result.save(output, 'PNG')
            return CroppedImage(
                output.getvalue(), width, height, 'image/png', 'crop-3x4.png'
            )
        result.save(output, 'JPEG', quality=95, subsampling=0)
        return CroppedImage(
            output.getvalue(), width, height, 'image/jpeg', 'crop-3x4.jpg'
        )
    except Image.DecompressionBombError as exc:
        raise MediaError(
            'crop_too_large', '图片超过本地解码限制。', 413
        ) from exc
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise MediaError(
            'crop_invalid',
            '无法解码此图片；请选择有效的 JPG、PNG 或 WebP。',
            422,
        ) from exc
