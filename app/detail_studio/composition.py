from __future__ import annotations

import io
from pathlib import Path
import zipfile

from PIL import Image, ImageOps, UnidentifiedImageError

from app.detail_studio import storage
from app.detail_studio.schemas import (
    CompositionRole,
    DetailCompositionImage,
    DetailProjectOut,
)
from app.detail_studio.spec import DetailStudioError

DEFAULT_SLICE_HEIGHT = 1500
MAX_EXPORT_PIXELS = 48_000_000


def set_composition_image_sync(
    project_id: str,
    role: CompositionRole,
    filename: str,
    data: bytes | None,
) -> DetailProjectOut:
    asset = None
    if data is not None:
        try:
            with Image.open(io.BytesIO(data)) as image:
                if image.width * image.height > MAX_EXPORT_PIXELS:
                    raise DetailStudioError(
                        'IMAGE_TOO_LARGE',
                        '组合素材像素数超出限制',
                        status_code=413,
                    )
        except (
            UnidentifiedImageError,
            OSError,
            Image.DecompressionBombError,
        ) as exc:
            raise DetailStudioError(
                'INVALID_IMAGE_BYTES', '无法读取组合素材', status_code=422
            ) from exc
        width, height, ext = storage.decode_and_measure_image_sync(data)
        rel_path = storage.save_slot_output_sync(
            project_id, f'composition_{role}', data, ext=ext
        )
        asset = DetailCompositionImage(
            filename=Path(filename).name,
            rel_path=rel_path,
            width=width,
            height=height,
        )
    return storage.update_project_sync(
        project_id,
        lambda project: project.model_copy(
            update={
                'composition': project.composition.model_copy(
                    update={role: asset}
                ),
            }
        ),
    )


def _write_slice(
    archive: zipfile.ZipFile, number: int, canvas: Image.Image, rows: int
) -> str:
    name = f'{number:03d}_detail.jpg'
    buf = io.BytesIO()
    canvas.crop((0, 0, canvas.width, rows)).save(buf, format='JPEG', quality=92)
    archive.writestr(name, buf.getvalue())
    return f'{name}: {canvas.width}x{rows}'


def pack_sliced_zip_sync(
    project_id: str,
    *,
    approved_only: bool,
    slice_height_px: int,
) -> tuple[str, bytes]:
    project = storage.get_project_sync(project_id)
    composition = project.composition
    attachments = [composition.prefix, composition.long, composition.suffix]
    body = [
        slot.image_rel_path
        for slot in sorted(project.slots, key=lambda slot: slot.index)
        if slot.image_rel_path
        and (
            not approved_only
            or (slot.human_review and slot.human_review.decision == 'approve')
        )
    ]
    if composition.long and not approved_only:
        body = [composition.long.rel_path]
    if not body:
        raise DetailStudioError('NO_EXPORTABLE_IMAGES', '没有可导出的详情正文')
    if not approved_only:
        if composition.prefix:
            body.insert(0, composition.prefix.rel_path)
        if composition.suffix:
            body.append(composition.suffix.rel_path)
    width = project.target_width_px
    buf = io.BytesIO()
    manifest = [
        f'Target width: {width}px',
        f'Maximum slice height: {slice_height_px}px',
    ]
    if approved_only and any(attachments):
        manifest.append(
            'Custom composition images are excluded from approved-only export.'
        )
    with zipfile.ZipFile(buf, 'w') as archive:
        canvas = Image.new('RGB', (width, slice_height_px), 'white')
        rows = 0
        number = 1
        total_pixels = 0
        for path in body:
            data = storage.read_project_rel_bytes_sync(project_id, path)
            try:
                with Image.open(io.BytesIO(data)) as opened:
                    if opened.width * opened.height > MAX_EXPORT_PIXELS:
                        raise DetailStudioError(
                            'EXPORT_TOO_LARGE',
                            '组合素材像素数超出限制',
                            status_code=413,
                        )
                    rgba = ImageOps.exif_transpose(opened).convert('RGBA')
            except (
                UnidentifiedImageError,
                OSError,
                Image.DecompressionBombError,
            ) as exc:
                raise DetailStudioError(
                    'INVALID_IMAGE_BYTES',
                    '有一张详情素材无法解码',
                    status_code=422,
                ) from exc
            scaled_height = max(1, round(rgba.height * width / rgba.width))
            total_pixels += scaled_height * width
            if total_pixels > MAX_EXPORT_PIXELS:
                raise DetailStudioError(
                    'EXPORT_TOO_LARGE',
                    '组合输出像素数超出限制',
                    status_code=413,
                )
            scaled = rgba.resize(
                (width, scaled_height), Image.Resampling.LANCZOS
            )
            offset = 0
            while offset < scaled_height:
                count = min(scaled_height - offset, slice_height_px - rows)
                piece = scaled.crop((0, offset, width, offset + count))
                canvas.paste(piece, (0, rows), piece)
                offset += count
                rows += count
                if rows == slice_height_px:
                    manifest.append(_write_slice(archive, number, canvas, rows))
                    rows = 0
                    number += 1
                    canvas = Image.new('RGB', (width, slice_height_px), 'white')
        if rows:
            manifest.append(_write_slice(archive, number, canvas, rows))
        archive.writestr('detail_manifest.txt', '\n'.join(manifest))
    return 'detail_slices.zip', buf.getvalue()
