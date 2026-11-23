"""Pure-Python PNG/JPEG decoding with optional Pillow fast path."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
import io
import struct
import zlib

PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'

_PNG_VALID_BIT_DEPTHS: dict[int, tuple[int, frozenset[int]]] = {
    0: (1, frozenset({1, 2, 4, 8, 16})),
    2: (3, frozenset({8, 16})),
    3: (1, frozenset({1, 2, 4, 8})),
    4: (2, frozenset({8, 16})),
    6: (4, frozenset({8, 16})),
}
_ADAM7_PASSES: tuple[tuple[int, int, int, int], ...] = (
    (0, 0, 8, 8),
    (4, 0, 8, 8),
    (0, 4, 4, 8),
    (2, 0, 4, 4),
    (0, 2, 2, 4),
    (1, 0, 2, 2),
    (0, 1, 1, 2),
)


class ReviewFormat(StrEnum):
    """Image container formats permitted by the 3:4 slot."""

    PNG = 'png'
    JPEG = 'jpeg'


class CorruptImageError(ValueError):
    """Raised when an image container or stream fails decoding."""


@dataclass(frozen=True)
class DecodedImage:
    """Measured dimensions, format, and blank-image status."""

    image_format: ReviewFormat
    width: int
    height: int
    is_blank: bool


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _unfilter_scanline(
    flt: int,
    scan: bytes,
    prev: bytes,
    bpp: int,
) -> bytearray:
    row_len = len(scan)
    if flt == 0:
        return bytearray(scan)
    curr = bytearray(row_len)
    if flt == 1:
        for i in range(row_len):
            left = curr[i - bpp] if i >= bpp else 0
            curr[i] = (scan[i] + left) & 0xFF
        return curr
    if flt == 2:
        for i in range(row_len):
            curr[i] = (scan[i] + prev[i]) & 0xFF
        return curr
    if flt == 3:
        for i in range(row_len):
            left = curr[i - bpp] if i >= bpp else 0
            curr[i] = (scan[i] + ((left + prev[i]) >> 1)) & 0xFF
        return curr
    if flt == 4:
        for i in range(row_len):
            left = curr[i - bpp] if i >= bpp else 0
            up = prev[i]
            up_left = prev[i - bpp] if i >= bpp else 0
            curr[i] = (scan[i] + _paeth(left, up, up_left)) & 0xFF
        return curr
    raise CorruptImageError(f'Unsupported PNG filter {flt}')


def _row_pixels_rgba(
    row: bytes | bytearray,
    width: int,
    color_type: int,
    bit_depth: int,
    palette: bytes | None,
    trns: bytes | None,
) -> list[tuple[int, int, int, int]]:
    pixels: list[tuple[int, int, int, int]] = []
    if color_type == 3:
        assert palette is not None
        num_entries = len(palette) // 3
        mask = (1 << bit_depth) - 1
        per_byte = 8 // bit_depth
        for x in range(width):
            if bit_depth == 8:
                idx = row[x]
            else:
                byte_val = row[x // per_byte]
                shift = 8 - bit_depth * ((x % per_byte) + 1)
                idx = (byte_val >> shift) & mask
            if idx >= num_entries:
                raise CorruptImageError('PNG palette index out of range')
            p = idx * 3
            alpha = trns[idx] if trns is not None and idx < len(trns) else 255
            pixels.append((palette[p], palette[p + 1], palette[p + 2], alpha))
        return pixels

    if bit_depth < 8:
        mask = (1 << bit_depth) - 1
        per_byte = 8 // bit_depth
        scale = 255 // mask
        for x in range(width):
            byte_val = row[x // per_byte]
            shift = 8 - bit_depth * ((x % per_byte) + 1)
            val = ((byte_val >> shift) & mask) * scale
            pixels.append((val, val, val, 255))
        return pixels

    step = 1 if bit_depth == 8 else 2
    channels = _PNG_VALID_BIT_DEPTHS[color_type][0]
    for x in range(width):
        base = x * channels * step
        vals = [row[base + c * step] for c in range(channels)]
        if color_type == 0:
            v = vals[0]
            pixels.append((v, v, v, 255))
        elif color_type == 2:
            pixels.append((vals[0], vals[1], vals[2], 255))
        elif color_type == 4:
            pixels.append((vals[0], vals[0], vals[0], vals[1]))
        else:
            pixels.append((vals[0], vals[1], vals[2], vals[3]))
    return pixels


class _BlankTracker:
    """Track whether all observed pixels are blank or a single solid color."""

    def __init__(self, tolerance: int) -> None:
        self.tolerance = tolerance
        self.first_rgba: tuple[int, int, int, int] | None = None
        self.all_transparent = True
        self.is_solid = True

    def observe(self, pixels: Sequence[tuple[int, int, int, int]]) -> bool:
        """Update tracker; return False once non-blank content is proven."""
        for rgba in pixels:
            if rgba[3] > 0:
                self.all_transparent = False
            if self.first_rgba is None:
                self.first_rgba = rgba
                continue
            if any(
                abs(rgba[i] - self.first_rgba[i]) > self.tolerance
                for i in range(4)
            ):
                self.is_solid = False
                if not self.all_transparent:
                    return False
        return True

    @property
    def is_blank(self) -> bool:
        return self.all_transparent or self.is_solid


def _check_png_passes(
    raw: bytes,
    width: int,
    height: int,
    bit_depth: int,
    color_type: int,
    interlace: int,
    palette: bytes | None,
    trns: bytes | None,
    solid_tolerance: int,
) -> bool:
    channels = _PNG_VALID_BIT_DEPTHS[color_type][0]
    bpp = max(1, (channels * bit_depth + 7) // 8)
    passes = [(0, 0, 1, 1)] if interlace == 0 else list(_ADAM7_PASSES)
    pass_specs: list[tuple[int, int, int]] = []
    expected_len = 0
    for x0, y0, dx, dy in passes:
        pw = (width - x0 + dx - 1) // dx if width > x0 else 0
        ph = (height - y0 + dy - 1) // dy if height > y0 else 0
        if pw == 0 or ph == 0:
            continue
        row_bytes = (pw * channels * bit_depth + 7) // 8
        expected_len += ph * (1 + row_bytes)
        pass_specs.append((pw, ph, row_bytes))
    if len(raw) != expected_len:
        raise CorruptImageError('PNG IDAT stream length mismatch')

    tracker = _BlankTracker(solid_tolerance)
    pos = 0
    for pw, ph, row_bytes in pass_specs:
        prev = bytes(row_bytes)
        solid_row_pattern: bytes | None = None
        for y in range(ph):
            flt = raw[pos]
            scan = raw[pos + 1 : pos + 1 + row_bytes]
            pos += 1 + row_bytes
            if solid_row_pattern is not None and (
                (flt == 0 and scan == solid_row_pattern)
                or (flt == 2 and scan == b'\x00' * row_bytes)
                or (
                    flt == 1
                    and bit_depth >= 8
                    and scan[:bpp] == solid_row_pattern[:bpp]
                    and scan[bpp:] == b'\x00' * (row_bytes - bpp)
                )
            ):
                prev = solid_row_pattern if flt != 0 else scan
                continue

            curr = _unfilter_scanline(flt, scan, prev, bpp)
            prev = bytes(curr)
            if (
                bit_depth >= 8
                and color_type != 3
                and y == 0
                and bytes(curr) == bytes(curr[:bpp]) * pw
            ):
                solid_row_pattern = bytes(curr)
            else:
                solid_row_pattern = None
            pixels = _row_pixels_rgba(
                curr, pw, color_type, bit_depth, palette, trns
            )
            if not tracker.observe(pixels):
                return False
    return tracker.is_blank


def _decode_png_bytes(
    data: bytes, *, solid_tolerance: int
) -> tuple[int, int, bool]:
    if not data.startswith(PNG_SIGNATURE):
        raise CorruptImageError('Invalid PNG signature')
    pos = len(PNG_SIGNATURE)
    ihdr: tuple[int, int, int, int, int] | None = None
    palette: bytes | None = None
    trns: bytes | None = None
    idat_chunks: list[bytes] = []
    saw_iend = False

    while pos < len(data):
        if pos + 12 > len(data):
            raise CorruptImageError('Truncated PNG chunk')
        length = struct.unpack('>I', data[pos : pos + 4])[0]
        chunk_type = data[pos + 4 : pos + 8]
        data_end = pos + 8 + length
        if data_end + 4 > len(data):
            raise CorruptImageError('Truncated PNG chunk payload')
        chunk_data = data[pos + 8 : data_end]
        expected_crc = struct.unpack('>I', data[data_end : data_end + 4])[0]
        actual_crc = zlib.crc32(chunk_type + chunk_data) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise CorruptImageError('PNG CRC mismatch')
        pos = data_end + 4

        if ihdr is None:
            if chunk_type != b'IHDR' or length != 13:
                raise CorruptImageError('Missing or malformed IHDR chunk')
            w, h, bit_depth, color_type, comp, flt_m, interlace = struct.unpack(
                '>IIBBBBB', chunk_data
            )
            if w <= 0 or h <= 0 or comp != 0 or flt_m != 0:
                raise CorruptImageError('Invalid PNG header parameters')
            if interlace not in (0, 1):
                raise CorruptImageError('Unsupported PNG interlace method')
            spec = _PNG_VALID_BIT_DEPTHS.get(color_type)
            if spec is None or bit_depth not in spec[1]:
                raise CorruptImageError('Invalid PNG color/bit-depth')
            ihdr = (w, h, bit_depth, color_type, interlace)
            continue

        if saw_iend:
            raise CorruptImageError('Unexpected data after PNG IEND')
        if chunk_type == b'PLTE':
            if length == 0 or length % 3 != 0:
                raise CorruptImageError('Invalid PNG palette')
            palette = chunk_data
        elif chunk_type == b'tRNS':
            trns = chunk_data
        elif chunk_type == b'IDAT':
            idat_chunks.append(chunk_data)
        elif chunk_type == b'IEND':
            if length != 0:
                raise CorruptImageError('Non-empty PNG IEND')
            saw_iend = True

    if ihdr is None or not saw_iend or not idat_chunks:
        raise CorruptImageError('Incomplete PNG image')
    w, h, bit_depth, color_type, interlace = ihdr
    if color_type == 3 and palette is None:
        raise CorruptImageError('Indexed PNG missing PLTE')
    try:
        raw = zlib.decompress(b''.join(idat_chunks))
    except zlib.error as exc:
        raise CorruptImageError('Corrupt PNG IDAT stream') from exc
    is_blank = _check_png_passes(
        raw,
        w,
        h,
        bit_depth,
        color_type,
        interlace,
        palette,
        trns,
        solid_tolerance,
    )
    return w, h, is_blank


def _decode_jpeg_bytes(data: bytes) -> tuple[int, int, bool]:
    if len(data) < 4 or data[:2] != b'\xff\xd8':
        raise CorruptImageError('Invalid JPEG SOI marker')
    pos = 2
    dims: tuple[int, int] | None = None
    saw_sos = False
    saw_eoi = False
    sof_markers = frozenset({
        0xC0,
        0xC1,
        0xC2,
        0xC3,
        0xC5,
        0xC6,
        0xC7,
        0xC9,
        0xCA,
        0xCB,
        0xCD,
        0xCE,
        0xCF,
    })

    while pos < len(data):
        if data[pos] != 0xFF:
            raise CorruptImageError('Malformed JPEG marker stream')
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1
        if pos >= len(data):
            raise CorruptImageError('Truncated JPEG marker')
        marker = data[pos]
        pos += 1

        if marker == 0xD9:
            saw_eoi = True
            break
        if marker in (0x00, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > len(data):
            raise CorruptImageError('Truncated JPEG segment length')
        seg_len = struct.unpack('>H', data[pos : pos + 2])[0]
        if seg_len < 2 or pos + seg_len > len(data):
            raise CorruptImageError('Invalid JPEG segment length')
        seg_data = data[pos + 2 : pos + seg_len]
        pos += seg_len

        if marker in sof_markers:
            if len(seg_data) < 6:
                raise CorruptImageError('Truncated JPEG SOF segment')
            _prec, height, width, components = struct.unpack(
                '>BHHB', seg_data[:6]
            )
            if width <= 0 or height <= 0 or components not in (1, 3, 4):
                raise CorruptImageError('Invalid JPEG dimensions')
            dims = (width, height)
        elif marker == 0xDA:
            if dims is None:
                raise CorruptImageError('JPEG SOS before SOF')
            saw_sos = True
            scan_start = pos
            while pos + 1 < len(data):
                if data[pos] == 0xFF:
                    nxt = data[pos + 1]
                    if nxt == 0x00 or nxt == 0xFF or 0xD0 <= nxt <= 0xD7:
                        pos += 2
                        continue
                    if nxt == 0xD9:
                        if pos <= scan_start:
                            raise CorruptImageError('Empty JPEG scan stream')
                        saw_eoi = True
                        pos += 2
                        break
                pos += 1
            break

    if dims is None or not saw_sos or not saw_eoi:
        raise CorruptImageError('Incomplete JPEG image')
    return dims[0], dims[1], False


def decode_image_bytes(
    data: bytes, *, solid_tolerance: int = 2
) -> DecodedImage:
    """Decode PNG or JPEG bytes and inspect dimensions and blankness."""
    try:
        from PIL import Image  # noqa: PLC0415 — lazy: Pillow is optional
    except ImportError:
        Image = None

    if Image is not None:
        try:
            with Image.open(io.BytesIO(data)) as img:
                img.verify()
            with Image.open(io.BytesIO(data)) as img:
                img.load()
                fmt_raw = (img.format or '').lower()
                if fmt_raw not in ('png', 'jpeg'):
                    raise CorruptImageError(f'Unsupported format {fmt_raw!r}')
                width, height = img.size
                if width <= 0 or height <= 0:
                    raise CorruptImageError('Non-positive image dimensions')
                rgba = img.convert('RGBA')
                (r0, r1), (g0, g1), (b0, b1), (a0, a1) = rgba.getextrema()
                is_blank = (a1 == 0) or (
                    r1 - r0 <= solid_tolerance
                    and g1 - g0 <= solid_tolerance
                    and b1 - b0 <= solid_tolerance
                    and a1 - a0 <= solid_tolerance
                )
                return DecodedImage(
                    image_format=ReviewFormat(fmt_raw),
                    width=width,
                    height=height,
                    is_blank=is_blank,
                )
        except CorruptImageError:
            raise
        except Exception as exc:
            raise CorruptImageError(f'PIL decode failed: {exc}') from exc

    if data.startswith(PNG_SIGNATURE):
        width, height, is_blank = _decode_png_bytes(
            data, solid_tolerance=solid_tolerance
        )
        return DecodedImage(
            image_format=ReviewFormat.PNG,
            width=width,
            height=height,
            is_blank=is_blank,
        )
    if data.startswith(b'\xff\xd8\xff'):
        width, height, is_blank = _decode_jpeg_bytes(data)
        return DecodedImage(
            image_format=ReviewFormat.JPEG,
            width=width,
            height=height,
            is_blank=is_blank,
        )
    raise CorruptImageError('Unsupported image format')
