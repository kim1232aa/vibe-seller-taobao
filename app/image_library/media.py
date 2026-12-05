from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import tempfile
from typing import BinaryIO
import zipfile

from fastapi import HTTPException

from app.image_library.paths import (
    LibraryPaths,
    contained_path,
    resolve_image_path,
    safe_archive_name,
)
from app.image_library.records import ImageRecord

try:
    from PIL import Image, ImageOps
except ImportError:
    Image = None
    ImageOps = None

THUMBNAIL_SIZE = (320, 320)
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_IMAGE_BYTES = 100 * 1024 * 1024


def image_mime(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0]
    return (
        mime
        if mime
        in {
            'image/png',
            'image/jpeg',
            'image/webp',
            'image/gif',
            'image/bmp',
        }
        else 'application/octet-stream'
    )


def fill_file_meta(record: ImageRecord, paths: LibraryPaths) -> None:
    """Read dimensions and size the source table never stored."""
    if record.width and record.height and record.size_bytes:
        return
    try:
        source = resolve_image_path(record, paths)
        record.size_bytes = source.stat().st_size
        if Image is not None:
            with Image.open(source) as opened:
                record.width, record.height = opened.size
    except (HTTPException, OSError, ValueError):
        return


def thumbnail(
    record: ImageRecord,
    paths: LibraryPaths,
    *,
    resolve_source: Callable[
        [ImageRecord, LibraryPaths], Path
    ] = resolve_image_path,
) -> Path:
    if Image is None or ImageOps is None:
        raise HTTPException(503, '未安装 Pillow，缩略图功能不可用')
    source = resolve_source(record, paths)
    stat = source.stat()
    if stat.st_size > MAX_IMAGE_BYTES:
        raise HTTPException(413, '图片超过缩略图处理的 100MB 上限')
    version = f'{record.id}:{source}:{stat.st_mtime_ns}:{stat.st_size}'
    key = hashlib.sha256(version.encode('utf-8')).hexdigest()
    cache_root = paths.data / 'image_library' / 'thumbnails'
    target = contained_path(
        str(cache_root / f'{key}.png'), (paths.data,), require_exists=False
    )
    if target.is_file():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with Image.open(source) as opened:
            transposed = ImageOps.exif_transpose(opened)
            scaled = ImageOps.contain(
                transposed.convert('RGBA'),
                THUMBNAIL_SIZE,
                Image.Resampling.LANCZOS,
            )
            canvas = Image.new('RGB', THUMBNAIL_SIZE, 'white')
            canvas.paste(
                scaled,
                ((320 - scaled.width) // 2, (320 - scaled.height) // 2),
                scaled,
            )
            with tempfile.NamedTemporaryFile(
                dir=target.parent, suffix='.tmp', delete=False
            ) as output:
                tmp_path = Path(output.name)
                canvas.save(output, format='PNG', optimize=True)
            os.replace(tmp_path, target)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, '无法生成缩略图，图片可能损坏或过大') from exc
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return target


def prompt_document(record: ImageRecord) -> str:
    missing = '未记录'
    return '\n'.join((
        f'模型：{record.model or missing}',
        f'时间：{record.created_at or missing}',
        f'时间来源：{record.time_origin}',
        f'来源：{record.source}',
        f'图片记录：{record.id}',
        f'店铺：{record.store_name or missing}',
        f'商品：{record.item_id or missing}',
        f'比例：{record.target_aspect or missing}',
        f'格位：{record.slot_index or missing}',
        f'方式：{record.generation_method or missing}',
        f'提示词来源：{record.prompt_origin}',
        '',
        '提示词：',
        record.prompt or missing,
        '',
        '用户附加提示词：',
        record.custom_prompt or missing,
        '',
        '参考图：',
        *record.reference_images,
        '',
        'AI 审核：',
        json.dumps(record.ai_review, ensure_ascii=False),
        '',
        '人工审核：',
        json.dumps(record.human_review, ensure_ascii=False),
        '',
        '生成备注：',
        record.generation_note or missing,
        '',
        '记录限制：',
        ', '.join(record.limitations) or '无',
        '历史记录未保存的字段无法还原；同一提示词也不保证生成相同像素。',
    ))


def pack_archive(
    records: list[ImageRecord],
    paths: LibraryPaths,
    *,
    trace: bool = False,
) -> BinaryIO:
    resolved = [
        (record, resolve_image_path(record, paths)) for record in records
    ]
    sizes = [path.stat().st_size for _, path in resolved]
    if (
        any(size > MAX_IMAGE_BYTES for size in sizes)
        or sum(sizes) > MAX_ARCHIVE_BYTES
    ):
        raise HTTPException(
            413, '下载包过大，请分批下载（单图 100MB、总计 512MB）'
        )
    with ExitStack() as cleanup:
        output = cleanup.enter_context(
            tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
        )
        with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
            used: set[str] = set()
            if trace:
                archive.writestr('prompt.txt', prompt_document(records[0]))
                used.add('prompt.txt')
            for index, (record, path) in enumerate(resolved, start=1):
                name = safe_archive_name(path.name)
                if not trace:
                    name = (
                        f'{record.source}/'
                        f'{safe_archive_name(record.candidate_id)}/{name}'
                    )
                if name in used:
                    name = f'{index}_{name}'
                used.add(name)
                archive.write(path, name)
        output.seek(0)
        cleanup.pop_all()
        return output


def archive_chunks(archive: BinaryIO) -> Iterator[bytes]:
    try:
        while chunk := archive.read(64 * 1024):
            yield chunk
    finally:
        archive.close()
