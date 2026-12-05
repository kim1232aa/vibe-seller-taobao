from __future__ import annotations

import io
from pathlib import Path
import struct

from fastapi import HTTPException

from app.image_library.media import Image, ImageOps

MAX_PSD_BYTES = 64 * 1024 * 1024
_MAX_PIXELS = 16_000_000
_HEADER = '>4sH6xHIIHH'


def _check_size(width: int, height: int) -> None:
    if min(width, height) <= 0 or max(width, height) > 30000:
        raise ValueError('invalid PSD dimensions')
    if width * height > _MAX_PIXELS:
        raise HTTPException(413, 'PSD 图像或图层像素过多')


def _pillow_required() -> None:
    if Image is None or ImageOps is None:
        raise HTTPException(503, '未安装 Pillow，PSD 功能不可用')


def export_psd(path: Path) -> bytes:
    _pillow_required()
    if path.stat().st_size > MAX_PSD_BYTES:
        raise HTTPException(413, '导出 PSD 的源图不能超过 64 MB')
    try:
        with Image.open(path) as image:
            _check_size(*image.size)
            source = ImageOps.exif_transpose(image).convert('RGBA')
        width, height = source.size
        channels = [
            (index, b'\0\0' + band.tobytes())
            for index, band in zip((0, 1, 2, -1), source.split(), strict=True)
        ]
        name = b'\x0fGenerated Image'
        extra = b'\0' * 8 + name
        record = (
            struct.pack('>iiiiH', 0, 0, height, width, 4)
            + b''.join(struct.pack('>hI', i, len(raw)) for i, raw in channels)
            + struct.pack(
                '>4s4sBBBBI', b'8BIM', b'norm', 255, 0, 0, 0, len(extra)
            )
            + extra
        )
        layers = b'\0\x01' + record + b''.join(raw for _, raw in channels)
        layers += b'\0' * (len(layers) % 2)
        masks = struct.pack('>I', len(layers)) + layers + b'\0' * 4
        composite = Image.new('RGB', source.size, 'white')
        composite.paste(source, mask=source.getchannel('A'))
        return b''.join((
            struct.pack(_HEADER, b'8BPS', 1, 3, height, width, 8, 3),
            struct.pack('>III', 0, 0, len(masks)),
            masks,
            b'\0\0',
            *(band.tobytes() for band in composite.split()),
        ))
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, '源图损坏或格式不支持，无法导出 PSD') from exc


class _Reader:
    def __init__(self, raw: memoryview):
        self.raw = raw
        self.pos = 0

    def take(self, size: int) -> memoryview:
        end = self.pos + size
        if end > len(self.raw):
            raise ValueError('truncated PSD section')
        result = self.raw[self.pos : end]
        self.pos = end
        return result

    def read(self, fmt: str) -> tuple:
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))

    def section(self) -> memoryview:
        return self.take(self.read('>I')[0])


def _packbits(payload: memoryview, width: int) -> bytes:
    reader = _Reader(payload)
    out = bytearray()
    while reader.pos < len(payload):
        flag = reader.read('>B')[0]
        if flag <= 127:
            out.extend(reader.take(flag + 1))
        elif flag >= 129:
            out.extend(bytes(reader.take(1)) * (257 - flag))
        if len(out) > width:
            raise ValueError('invalid PSD row length')
    if len(out) != width:
        raise ValueError('invalid PSD row length')
    return bytes(out)


def _plane(payload: memoryview, width: int, height: int) -> bytes:
    reader = _Reader(payload)
    compression = reader.read('>H')[0]
    if compression == 0:
        return bytes(reader.take(width * height))
    if compression == 1:
        counts = reader.read(f'>{height}H')
        return b''.join(_packbits(reader.take(size), width) for size in counts)
    raise NotImplementedError('unsupported PSD compression')


def _layer_preview(masks: memoryview, width: int, height: int):
    if not masks:
        return None
    layers = _Reader(_Reader(masks).section())
    if not layers.raw:
        return None
    count = abs(layers.read('>h')[0])
    if count > 256:
        return None
    records = []
    for _ in range(count):
        top, left, bottom, right, n = layers.read('>iiiiH')
        channels = [layers.read('>hI') for _ in range(n)]
        signature, blend, opacity, _, flags, _ = layers.read('>4s4sBBBB')
        extra = _Reader(layers.section())
        mask = extra.section()
        if signature != b'8BIM' or blend != b'norm' or mask:
            return None
        records.append((top, left, bottom, right, opacity, flags, channels))
    decoded = []
    pixels = 0
    for top, left, bottom, right, opacity, flags, channels in records:
        w, h = right - left, bottom - top
        if w > 0 and h > 0 and not flags & 2:
            _check_size(w, h)
            pixels += w * h
            if pixels > 2 * _MAX_PIXELS:
                raise HTTPException(413, 'PSD 图层总像素过多')
        planes = {}
        for channel, length in channels:
            payload = layers.take(length)
            if w > 0 and h > 0 and not flags & 2 and channel in (0, 1, 2, -1):
                planes[channel] = Image.frombytes(
                    'L', (w, h), _plane(payload, w, h)
                )
        if not all(i in planes for i in (0, 1, 2)):
            continue
        alpha = planes.get(-1) or Image.new('L', (w, h), 255)
        if opacity != 255:
            alpha = alpha.point([i * opacity // 255 for i in range(256)])
        decoded.append((
            left,
            top,
            Image.merge('RGBA', (planes[0], planes[1], planes[2], alpha)),
        ))
    if not decoded:
        return None
    canvas = Image.new('RGBA', (width, height))
    for left, top, layer in reversed(decoded):
        canvas.alpha_composite(layer, (left, top))
    return canvas


def import_psd(data: bytes) -> tuple[bytes, int, int]:
    _pillow_required()
    if len(data) > MAX_PSD_BYTES:
        raise HTTPException(413, 'PSD 文件不能超过 64 MB')
    try:
        reader = _Reader(memoryview(data))
        magic, version, channels, height, width, depth, mode = reader.read(
            _HEADER
        )
        if (magic, version) != (b'8BPS', 1) or not 1 <= channels <= 56:
            raise ValueError('unsupported PSD header')
        _check_size(width, height)
        reader.section()
        reader.section()
        masks = reader.section()
        preview = None
        if (depth, mode) == (8, 3) and channels >= 3:
            try:
                preview = _layer_preview(masks, width, height)
            except NotImplementedError:
                pass
        if preview is None:
            with Image.open(io.BytesIO(data), formats=['PSD']) as image:
                preview = image.convert('RGBA')
        with preview, io.BytesIO() as output:
            preview.info.clear()
            preview.save(output, format='PNG')
            return output.getvalue(), width, height
    except (
        OSError,
        ValueError,
        SyntaxError,
        KeyError,
        struct.error,
        Image.DecompressionBombError,
    ) as exc:
        raise HTTPException(
            422,
            '无法读取 PSD v1：需要可合成的 8 位 RGB 像素层或可读的合成预览',
        ) from exc
