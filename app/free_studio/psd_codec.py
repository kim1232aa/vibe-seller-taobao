"""Pure-Pillow + struct single-layer RGBA PSD exporter and reader.

Ported conceptually from the reference image service so Free Studio can
export generated assets to PSD and import designer PSD files as PNG references
without adding third-party dependencies such as ``psd-tools``.
"""

from __future__ import annotations

import io
import struct
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

from app.free_studio import FreeStudioError

_PSD_SIGNATURE = b'8BPS'


def _pack_pascal_name(name: str) -> bytes:
    raw = str(name or 'Layer').encode('macroman', errors='replace')[:255]
    payload = bytes([len(raw)]) + raw
    pad = (4 - (len(payload) % 4)) % 4
    return payload + (b'\x00' * pad)


def _psd_channel_payload(rgba: Image.Image, channel: int) -> bytes:
    bands = rgba.split()
    data = bands[3].tobytes() if channel == -1 else bands[channel].tobytes()
    return struct.pack('>H', 0) + data


def _psd_layer_record(
    name: str,
    width: int,
    height: int,
    channel_payloads: list[tuple[int, bytes]],
) -> bytes:
    channels = b''.join(
        struct.pack('>hI', channel_id, len(payload))
        for channel_id, payload in channel_payloads
    )
    extra = (
        struct.pack('>I', 0) + struct.pack('>I', 0) + _pack_pascal_name(name)
    )
    return (
        struct.pack('>iiiiH', 0, 0, height, width, len(channel_payloads))
        + channels
        + b'8BIM'
        + b'norm'
        + struct.pack('>BBBB', 255, 0, 0, 0)
        + struct.pack('>I', len(extra))
        + extra
    )


def image_bytes_to_psd_bytes(
    raw_bytes: bytes, *, layer_name: str = 'Free Studio Layer'
) -> bytes:
    """Convert any Pillow-readable image into a single-layer RGBA PSD."""
    if not raw_bytes:
        raise FreeStudioError('empty_image', '图片内容为空', status_code=400)
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            opened.load()
            source = ImageOps.exif_transpose(opened).convert('RGBA')
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise FreeStudioError(
            'invalid_image', f'无法解析图片为 PSD: {exc}', status_code=400
        ) from exc

    width, height = source.size
    flattened = Image.new('RGB', (width, height), 'white')
    flattened.paste(source, mask=source.getchannel('A'))

    payloads = [
        (0, _psd_channel_payload(source, 0)),
        (1, _psd_channel_payload(source, 1)),
        (2, _psd_channel_payload(source, 2)),
        (-1, _psd_channel_payload(source, -1)),
    ]
    layer_records = _psd_layer_record(layer_name, width, height, payloads)
    layer_pixels = b''.join(payload for _, payload in payloads)
    layer_info = struct.pack('>h', 1) + layer_records + layer_pixels
    if len(layer_info) % 2:
        layer_info += b'\x00'
    layer_and_mask = (
        struct.pack('>I', len(layer_info)) + layer_info + struct.pack('>I', 0)
    )
    r, g, b = flattened.split()
    image_data = struct.pack('>H', 0) + r.tobytes() + g.tobytes() + b.tobytes()
    header = (
        _PSD_SIGNATURE
        + struct.pack('>H', 1)
        + (b'\x00' * 6)
        + struct.pack('>HIIHH', 3, height, width, 8, 3)
    )
    return (
        header
        + struct.pack('>I', 0)
        + struct.pack('>I', 0)
        + struct.pack('>I', len(layer_and_mask))
        + layer_and_mask
        + image_data
    )


def _u16(data: bytes, offset: int) -> tuple[int, int]:
    return struct.unpack_from('>H', data, offset)[0], offset + 2


def _i16(data: bytes, offset: int) -> tuple[int, int]:
    return struct.unpack_from('>h', data, offset)[0], offset + 2


def _u32(data: bytes, offset: int) -> tuple[int, int]:
    return struct.unpack_from('>I', data, offset)[0], offset + 4


def _i32(data: bytes, offset: int) -> tuple[int, int]:
    return struct.unpack_from('>i', data, offset)[0], offset + 4


def _packbits_decode(payload: bytes, expected: int) -> bytes:
    out = bytearray()
    offset = 0
    while offset < len(payload) and len(out) < expected:
        marker = payload[offset]
        offset += 1
        if marker <= 127:
            count = marker + 1
            out.extend(payload[offset : offset + count])
            offset += count
        elif marker >= 129:
            count = 257 - marker
            if offset >= len(payload):
                break
            out.extend(payload[offset : offset + 1] * count)
            offset += 1
    if len(out) < expected:
        out.extend(b'\x00' * (expected - len(out)))
    return bytes(out[:expected])


def _decode_channel(payload: bytes, width: int, height: int) -> bytes:
    if len(payload) < 2:
        raise ValueError('empty psd channel')
    compression = struct.unpack_from('>H', payload, 0)[0]
    body = payload[2:]
    expected = width * height
    if compression == 0:
        return body[:expected].ljust(expected, b'\x00')
    if compression == 1:
        counts_len = height * 2
        if len(body) < counts_len:
            raise ValueError('invalid psd rle channel')
        row_counts = [
            struct.unpack_from('>H', body, idx * 2)[0] for idx in range(height)
        ]
        offset = counts_len
        rows: list[bytes] = []
        for count in row_counts:
            rows.append(_packbits_decode(body[offset : offset + count], width))
            offset += count
        return b''.join(rows)[:expected].ljust(expected, b'\x00')
    raise ValueError(f'unsupported psd compression: {compression}')


def _decode_psd_layers_rgba(data: bytes) -> Image.Image | None:
    if len(data) < 30 or data[:4] != _PSD_SIGNATURE:
        return None
    try:
        offset = 4
        version, offset = _u16(data, offset)
        if version != 1:
            return None
        offset += 6
        channels, offset = _u16(data, offset)
        height, offset = _u32(data, offset)
        width, offset = _u32(data, offset)
        depth, offset = _u16(data, offset)
        color_mode, offset = _u16(data, offset)
        if (
            depth != 8
            or color_mode != 3
            or width <= 0
            or height <= 0
            or width > 16384
            or height > 16384
            or channels < 3
        ):
            return None

        color_len, offset = _u32(data, offset)
        offset += color_len
        resource_len, offset = _u32(data, offset)
        offset += resource_len
        layer_mask_len, offset = _u32(data, offset)
        layer_mask_end = offset + layer_mask_len
        if layer_mask_len <= 4 or layer_mask_end > len(data):
            return None

        layer_info_len, offset = _u32(data, offset)
        layer_info_end = offset + layer_info_len
        if layer_info_len <= 2 or layer_info_end > layer_mask_end:
            return None
        layer_count_raw, offset = _i16(data, offset)
        layer_count = abs(layer_count_raw)
        if layer_count == 0 or layer_count > 256:
            return None

        records: list[dict[str, Any]] = []
        for _ in range(layer_count):
            top, offset = _i32(data, offset)
            left, offset = _i32(data, offset)
            bottom, offset = _i32(data, offset)
            right, offset = _i32(data, offset)
            channel_count, offset = _u16(data, offset)
            channel_infos: list[tuple[int, int]] = []
            for _ in range(channel_count):
                cid, offset = _i16(data, offset)
                clen, offset = _u32(data, offset)
                channel_infos.append((cid, clen))
            if data[offset : offset + 4] != b'8BIM':
                return None
            offset += 8  # signature + blend mode
            opacity = data[offset]
            offset += 2  # opacity + clipping
            flags = data[offset]
            offset += 2  # flags + filler
            extra_len, offset = _u32(data, offset)
            offset += extra_len
            records.append({
                'top': top,
                'left': left,
                'bottom': bottom,
                'right': right,
                'opacity': opacity,
                'visible': (flags & 0x02) == 0,
                'channels': channel_infos,
            })

        canvas = Image.new('RGBA', (width, height), (0, 0, 0, 0))
        for rec in records:
            lw = max(0, int(rec['right']) - int(rec['left']))
            lh = max(0, int(rec['bottom']) - int(rec['top']))
            ch_map: dict[int, bytes] = {}
            for cid, clen in rec['channels']:
                payload = data[offset : offset + clen]
                offset += clen
                if lw > 0 and lh > 0 and cid in (-1, 0, 1, 2):
                    ch_map[cid] = _decode_channel(payload, lw, lh)
            if (
                not rec['visible']
                or lw == 0
                or lh == 0
                or not all(k in ch_map for k in (0, 1, 2))
            ):
                continue
            r = Image.frombytes('L', (lw, lh), ch_map[0])
            g = Image.frombytes('L', (lw, lh), ch_map[1])
            b = Image.frombytes('L', (lw, lh), ch_map[2])
            if -1 in ch_map:
                a = Image.frombytes('L', (lw, lh), ch_map[-1])
            else:
                a = Image.new('L', (lw, lh), 255)
            opacity = int(rec['opacity'])
            if opacity < 255:
                a = a.point(lambda px, op=opacity: round(px * op / 255))
            layer_img = Image.merge('RGBA', (r, g, b, a))
            canvas.alpha_composite(
                layer_img, (int(rec['left']), int(rec['top']))
            )
        return canvas
    except (IndexError, ValueError, struct.error, OSError):
        return None


def psd_bytes_to_png_bytes(raw_bytes: bytes) -> bytes:
    """Decode a PSD binary into PNG bytes using layers or Pillow composite."""
    if len(raw_bytes) < 4 or raw_bytes[:4] != _PSD_SIGNATURE:
        raise FreeStudioError(
            'invalid_psd', '文件不是有效的 PSD (8BPS) 格式', status_code=400
        )

    decoded = _decode_psd_layers_rgba(raw_bytes)
    if decoded is None:
        try:
            with Image.open(io.BytesIO(raw_bytes)) as opened:
                opened.load()
                decoded = ImageOps.exif_transpose(opened).convert('RGBA')
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise FreeStudioError(
                'invalid_psd',
                f'无法解析 PSD 图层或合成画面: {exc}',
                status_code=400,
            ) from exc

    buf = io.BytesIO()
    decoded.save(buf, format='PNG', optimize=True)
    return buf.getvalue()
