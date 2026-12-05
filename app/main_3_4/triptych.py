"""27:16 triptych slicing: white-border trim + seam detection (from OneMix).

Generate one 27:16 image (= three 9:16 frames) and split it into three
consistent buyer-show photos. Pure Pillow + numpy, no network.
"""

from __future__ import annotations

import io
from pathlib import Path

import numpy as np
from PIL import Image

WHITE_THRESHOLD = 238
WHITE_MAX_STD = 14.0


def is_white_col(
    col_arr: np.ndarray, threshold: int = WHITE_THRESHOLD, max_std: float = WHITE_MAX_STD
) -> bool:
    mean_val = float(col_arr.mean())
    return mean_val >= threshold and float(col_arr.std()) <= max_std


def is_white_row(
    row_arr: np.ndarray, threshold: int = WHITE_THRESHOLD, max_std: float = WHITE_MAX_STD
) -> bool:
    mean_val = float(row_arr.mean())
    return mean_val >= threshold and float(row_arr.std()) <= max_std


def trim_white_borders(
    img: Image.Image,
    max_trim_pct: float = 0.04,
    max_trim_px: int = 20,
    threshold: int = WHITE_THRESHOLD,
    max_std: float = WHITE_MAX_STD,
) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """Trim near-white borders; returns (image, (left, right, top, bottom))."""
    arr = np.array(img.convert('RGB'))
    height, width, _ = arr.shape
    limit_w = min(int(width * max_trim_pct), max_trim_px)
    limit_h = min(int(height * max_trim_pct), max_trim_px)

    left = 0
    for x in range(limit_w):
        if is_white_col(arr[:, x], threshold=threshold, max_std=max_std):
            left = x + 1
        else:
            break

    right = 0
    for x in range(width - 1, max(width - 1 - limit_w, -1), -1):
        if is_white_col(arr[:, x], threshold=threshold, max_std=max_std):
            right = width - x
        else:
            break

    top = 0
    for y in range(limit_h):
        if is_white_row(arr[y, :], threshold=threshold, max_std=max_std):
            top = y + 1
        else:
            break

    bottom = 0
    for y in range(height - 1, max(height - 1 - limit_h, -1), -1):
        if is_white_row(arr[y, :], threshold=threshold, max_std=max_std):
            bottom = height - y
        else:
            break

    if left > 0 or right > 0 or top > 0 or bottom > 0:
        crop_box = (left, top, width - right, height - bottom)
        return img.crop(crop_box), (left, right, top, bottom)
    return img, (0, 0, 0, 0)


def find_seam_range(
    col_means: np.ndarray,
    center: int,
    search_radius: int = 30,
    threshold: int = WHITE_THRESHOLD,
    col_stds: np.ndarray | None = None,
) -> tuple[int, int]:
    """Locate the continuous white seam nearest ``center``; (start, end)."""
    width = len(col_means)
    start = max(0, center - search_radius)
    end = min(width, center + search_radius)

    white_cols = set()
    for x in range(start, end):
        is_w = col_means[x] >= threshold
        if is_w and col_stds is not None:
            is_w = bool(col_stds[x] <= 14.0)
        if is_w:
            white_cols.add(x)

    if not white_cols:
        return center, center

    sorted_cols = sorted(white_cols)
    intervals: list[tuple[int, int]] = []
    cur_start = sorted_cols[0]
    cur_end = sorted_cols[0]
    for c in sorted_cols[1:]:
        if c == cur_end + 1:
            cur_end = c
        else:
            intervals.append((cur_start, cur_end))
            cur_start = c
            cur_end = c
    intervals.append((cur_start, cur_end))

    best_interval = None
    for a, b in intervals:
        if a <= center <= b:
            best_interval = (a, b)
            break
    if not best_interval:
        best_interval = min(
            intervals, key=lambda iv: min(abs(iv[0] - center), abs(iv[1] - center))
        )

    min_dist = min(
        abs(best_interval[0] - center), abs(best_interval[1] - center)
    )
    if min_dist > 18:
        return center, center

    pad_min = max(0, best_interval[0] - 1)
    pad_max = min(width - 1, best_interval[1] + 1)
    return pad_min, pad_max


def split_triptych_image(img: Image.Image) -> list[Image.Image]:
    """Split a 27:16 image into three border-trimmed 9:16 frames."""
    img, _ = trim_white_borders(img, max_trim_px=10, threshold=WHITE_THRESHOLD)
    width, height = img.size
    arr = np.array(img.convert('RGB'))
    col_means = arr.mean(axis=(0, 2))
    col_stds = arr.std(axis=(0, 2))

    s1_start, s1_end = find_seam_range(
        col_means,
        int(round(width / 3.0)),
        search_radius=30,
        threshold=WHITE_THRESHOLD,
        col_stds=col_stds,
    )
    s2_start, s2_end = find_seam_range(
        col_means,
        int(round(2.0 * width / 3.0)),
        search_radius=30,
        threshold=WHITE_THRESHOLD,
        col_stds=col_stds,
    )

    crops = [
        img.crop((0, 0, s1_start, height)),
        img.crop((min(s1_end + 1, s2_start), 0, s2_start, height)),
        img.crop((min(s2_end + 1, width), 0, width, height)),
    ]
    return [trim_white_borders(c, max_trim_px=20, threshold=WHITE_THRESHOLD)[0] for c in crops]


def _validated_stem(value: str) -> str:
    stem = (value or '').strip()
    if (
        not stem
        or stem in {'.', '..'}
        or '/' in stem
        or '\\' in stem
        or '\x00' in stem
        or Path(stem).is_absolute()
    ):
        raise ValueError('original_stem must be a single safe path component')
    return stem


def split_triptych(
    triptych_bytes: bytes,
    original_stem: str,
    output_dir: str | Path,
    panorama_dir: str | Path | None = None,
    overwrite: bool = False,
) -> dict:
    """Split bytes into ``*_01_连拍.png`` etc.; optionally save the panorama."""
    original_stem = _validated_stem(original_stem)
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    with Image.open(io.BytesIO(triptych_bytes)) as source:
        img = source.convert('RGB')
    img, _ = trim_white_borders(img, max_trim_px=10, threshold=WHITE_THRESHOLD)

    panorama_path = None
    if panorama_dir:
        pano_dir = Path(panorama_dir)
        pano_dir.mkdir(parents=True, exist_ok=True)
        panorama_path = pano_dir / f'{original_stem}_全景_27比16.png'

    crops = split_triptych_image(img)
    output_paths = [
        out_path / f'{original_stem}_{idx:02d}_连拍.png'
        for idx in range(1, len(crops) + 1)
    ]
    if not overwrite:
        existing = [p for p in output_paths if p.exists()]
        if panorama_path and panorama_path.exists():
            existing.append(panorama_path)
        if existing:
            raise FileExistsError(f'三联图输出已存在，未覆盖: {existing[0].name}')

    if panorama_path:
        img.save(panorama_path, format='PNG')
    paths = []
    for crop, path in zip(crops, output_paths, strict=True):
        crop.save(path, format='PNG')
        paths.append(str(path).replace('\\', '/'))

    return {
        'original_size': img.size,
        'split_sizes': [c.size for c in crops],
        'panorama_path': (
            str(panorama_path).replace('\\', '/') if panorama_path else None
        ),
        'split_paths': paths,
    }
