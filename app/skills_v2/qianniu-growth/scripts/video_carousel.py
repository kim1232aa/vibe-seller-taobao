#!/usr/bin/env python3
"""Cross-platform CRF17 2.5M product video carousel generator.

Renders product main/SKU images into a silent MP4 with a complete cover
at frame 0, gentle zoom and Y-axis card flips. The canvas defaults to
1080x1080; use --width and --height together for another aspect ratio.

Cross-platform design:
  - Discovers `ffmpeg` via `shutil.which('ffmpeg')` (or `--ffmpeg`).
  - Discovers CJK fonts dynamically on macOS, Windows (via WINDIR /
    SystemRoot env vars, never hardcoded drive paths), and Linux, with
    `--font` override and `ImageFont.load_default()` fallback.
  - Zero platform-specific binaries or shell assumptions.

Usage
-----
  video_carousel.py img1.jpg img2.jpg -o 100000000001.mp4
  video_carousel.py img1.jpg -o out.mp4 --caption "型号参数演示" --font /path/font.ttc
  video_carousel.py --check-env
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator, Sequence
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading

try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps
except ImportError:
    Image = None
    ImageDraw = None
    ImageFont = None
    ImageOps = None

DEFAULT_SIZE = 1080
DEFAULT_FPS = 30
DEFAULT_CRF = 17
DEFAULT_BITRATE = '2500k'
DEFAULT_MAXRATE = DEFAULT_BITRATE
DEFAULT_BUFSIZE = '5000k'
DEFAULT_HOLD_SEC = 1.8
DEFAULT_TRANSITION_SEC = 0.4
DEFAULT_PADDING = 36
DEFAULT_BG = (255, 255, 255)

_MACOS_FONT_CANDIDATES: tuple[str, ...] = (
    '/System/Library/Fonts/PingFang.ttc',
    '/System/Library/Fonts/Hiragino Sans GB.ttc',
    '/System/Library/Fonts/STHeiti Medium.ttc',
    '/System/Library/Fonts/STHeiti Light.ttc',
    '/System/Library/Fonts/Supplemental/Songti.ttc',
    '/Library/Fonts/Arial Unicode.ttf',
)

_WINDOWS_FONT_NAMES: tuple[str, ...] = (
    'msyh.ttc',
    'msyhbd.ttc',
    'simhei.ttf',
    'simsun.ttc',
    'Deng.ttf',
)

_LINUX_FONT_CANDIDATES: tuple[str, ...] = (
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc',
    '/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc',
    '/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf',
)

_USER_FONT_NAMES: tuple[str, ...] = (
    'NotoSansCJK-Regular.ttc',
    'NotoSansSC-Regular.otf',
    'SourceHanSansSC-Regular.otf',
    'PingFang.ttc',
    'wqy-zenhei.ttc',
)


def candidate_cjk_font_paths(
    *,
    platform: str | None = None,
    extra_dirs: Sequence[str | Path] | None = None,
) -> list[Path]:
    """Return ordered CJK font candidate paths for the target OS."""
    plat = (platform or sys.platform).lower()
    paths: list[Path] = []

    env_font = os.environ.get('QIANNIU_CJK_FONT', '').strip()
    if env_font:
        paths.append(Path(env_font))

    for directory in extra_dirs or ():
        base = Path(directory)
        for name in (*_WINDOWS_FONT_NAMES, *_USER_FONT_NAMES):
            paths.append(base / name)

    if plat == 'darwin':
        paths.extend(Path(p) for p in _MACOS_FONT_CANDIDATES)
        user_lib = Path.home() / 'Library' / 'Fonts'
        paths.extend(user_lib / name for name in _USER_FONT_NAMES)
    elif plat.startswith('win'):
        win_root = (
            os.environ.get('WINDIR') or os.environ.get('SYSTEMROOT') or ''
        ).strip()
        if win_root:
            font_dir = Path(win_root) / 'Fonts'
            paths.extend(font_dir / name for name in _WINDOWS_FONT_NAMES)
        local_app = os.environ.get('LOCALAPPDATA', '').strip()
        if local_app:
            user_fonts = Path(local_app) / 'Microsoft' / 'Windows' / 'Fonts'
            paths.extend(
                user_fonts / name
                for name in (*_WINDOWS_FONT_NAMES, *_USER_FONT_NAMES)
            )
    else:
        paths.extend(Path(p) for p in _LINUX_FONT_CANDIDATES)
        local_fonts = Path.home() / '.local' / 'share' / 'fonts'
        paths.extend(local_fonts / name for name in _USER_FONT_NAMES)

    return paths


def discover_cjk_font(
    font_override: str | Path | None = None,
    *,
    platform: str | None = None,
    extra_dirs: Sequence[str | Path] | None = None,
) -> Path | None:
    """Locate a usable CJK font file across macOS, Windows, and Linux.

    When *font_override* is passed, validates that it exists and raises
    ``FileNotFoundError`` otherwise so typos fail fast.
    """
    if font_override is not None and str(font_override).strip():
        explicit = Path(font_override).expanduser()
        if not explicit.is_file():
            raise FileNotFoundError(f'font override not found: {explicit}')
        return explicit

    for candidate in candidate_cjk_font_paths(
        platform=platform, extra_dirs=extra_dirs
    ):
        if candidate.is_file():
            return candidate
    return None


def find_ffmpeg(override: str | None = None) -> str:
    """Locate the `ffmpeg` binary via `shutil.which('ffmpeg')` or override."""
    if override:
        explicit = Path(override).expanduser()
        if explicit.is_file():
            return str(explicit)
        resolved = shutil.which(override)
        if resolved:
            return resolved
        raise FileNotFoundError(f'ffmpeg binary not found: {override}')

    found = shutil.which('ffmpeg')
    if not found:
        raise FileNotFoundError(
            'ffmpeg not found on PATH; install via Homebrew '
            '(`brew install ffmpeg`), apt (`apt install ffmpeg`), or winget '
            '(`winget install Gyan.FFmpeg`)'
        )
    return found


def _require_pillow() -> None:
    if Image is None or ImageDraw is None or ImageFont is None:
        raise RuntimeError(
            'Pillow is required (install via `pip install Pillow`)'
        )


def _load_font(font_path: Path | None, font_size: int):
    _require_pillow()
    if font_path is not None:
        try:
            return ImageFont.truetype(str(font_path), font_size)
        except OSError:
            pass
    return ImageFont.load_default()


def _canvas_dimensions(
    size: int, width: int | None, height: int | None
) -> tuple[int, int]:
    if (width is None) != (height is None):
        raise ValueError('width and height must be specified together')
    if width is None or height is None:
        width = height = size
    if width <= 0 or height <= 0:
        raise ValueError('canvas dimensions must be positive')
    return width, height


def prepare_card_image(
    source: str | Path,
    *,
    size: int = DEFAULT_SIZE,
    width: int | None = None,
    height: int | None = None,
    bg: tuple[int, int, int] = DEFAULT_BG,
    padding: int = DEFAULT_PADDING,
    caption: str = '',
    font_path: Path | None = None,
):
    """Fit the whole image onto a white canvas, centered above any caption."""
    width, height = _canvas_dimensions(size, width, height)
    _require_pillow()
    with Image.open(source) as raw:
        oriented = ImageOps.exif_transpose(raw)
        if oriented.mode in ('RGBA', 'LA') or (
            oriented.mode == 'P' and 'transparency' in oriented.info
        ):
            rgba = oriented.convert('RGBA')
            base = Image.new('RGBA', rgba.size, (*bg, 255))
            img = Image.alpha_composite(base, rgba).convert('RGB')
        else:
            img = oriented.convert('RGB')

    caption_h = int(height * 0.1) if caption.strip() else 0
    image_h = height - caption_h
    box_w = max(1, width - 2 * padding)
    box_h = max(1, image_h - 2 * padding)
    img.thumbnail((box_w, box_h), Image.Resampling.LANCZOS)

    canvas = Image.new('RGB', (width, height), bg)
    offset_x = (width - img.width) // 2
    offset_y = (image_h - img.height) // 2
    canvas.paste(img, (offset_x, offset_y))

    if caption.strip():
        draw = ImageDraw.Draw(canvas)
        font = _load_font(font_path, max(24, min(width, height) // 28))
        bbox = draw.textbbox((0, 0), caption.strip(), font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        tx = max(padding, (width - tw) // 2)
        ty = image_h + max(0, (caption_h - th) // 2) - bbox[1]
        draw.text((tx, ty), caption.strip(), fill=(34, 34, 34), font=font)

    return canvas


def _zoom_frame(card, scale: float):
    """Return a gentle center-zoomed frame (scale=1.0 returns exact cover)."""
    if abs(scale - 1.0) < 1e-4:
        return card.copy()
    width, height = card.size
    scaled_w = max(width, round(width * scale))
    scaled_h = max(height, round(height * scale))
    enlarged = card.resize((scaled_w, scaled_h), Image.Resampling.LANCZOS)
    crop_x = (scaled_w - width) // 2
    crop_y = (scaled_h - height) // 2
    return enlarged.crop((crop_x, crop_y, crop_x + width, crop_y + height))


def _flip_frame(card_a, card_b, progress: float, bg: tuple[int, int, int]):
    """Render one Y-axis 3D card-flip transition frame (0.0 -> 1.0)."""
    angle = progress * math.pi
    cos_val = math.cos(angle)
    active = card_a if cos_val >= 0 else card_b
    width, height = active.size
    flipped_w = max(2, round(width * abs(cos_val)))
    squashed = active.resize((flipped_w, height), Image.Resampling.BILINEAR)
    frame = Image.new('RGB', (width, height), bg)
    frame.paste(squashed, ((width - flipped_w) // 2, 0))
    return frame


def iter_carousel_frames(
    cards: Sequence,
    *,
    size: int = DEFAULT_SIZE,
    width: int | None = None,
    height: int | None = None,
    fps: int = DEFAULT_FPS,
    hold_sec: float = DEFAULT_HOLD_SEC,
    transition_sec: float = DEFAULT_TRANSITION_SEC,
    bg: tuple[int, int, int] = DEFAULT_BG,
) -> Iterator:
    """Yield RGB PIL frames; frame 0 is always full crisp cover card 0."""
    if not cards:
        raise ValueError('at least one card image is required')
    canvas = _canvas_dimensions(size, width, height)
    if any(card.size != canvas for card in cards):
        raise ValueError('all cards must match the carousel canvas dimensions')
    hold_frames = max(1, int(round(hold_sec * fps)))
    trans_frames = max(1, int(round(transition_sec * fps)))

    for idx, card in enumerate(cards):
        for step in range(hold_frames):
            ratio = step / max(1, hold_frames - 1) if hold_frames > 1 else 0.0
            scale = 1.0 + 0.04 * ratio
            yield _zoom_frame(card, scale)

        if len(cards) > 1:
            next_card = cards[(idx + 1) % len(cards)]
            for step in range(trans_frames):
                prog = (step + 1) / (trans_frames + 1)
                yield _flip_frame(card, next_card, prog, bg)


def build_ffmpeg_command(
    ffmpeg_bin: str,
    output_path: str | Path,
    *,
    size: int = DEFAULT_SIZE,
    width: int | None = None,
    height: int | None = None,
    fps: int = DEFAULT_FPS,
    crf: int = DEFAULT_CRF,
    bitrate: str = DEFAULT_BITRATE,
    maxrate: str = DEFAULT_MAXRATE,
    bufsize: str = DEFAULT_BUFSIZE,
) -> list[str]:
    """Construct the cross-platform rawvideo -> H.264 MP4 ffmpeg argv."""
    width, height = _canvas_dimensions(size, width, height)
    if width % 2 or height % 2:
        raise ValueError('yuv420p requires even canvas dimensions')
    return [
        ffmpeg_bin,
        '-y',
        '-loglevel',
        'error',
        '-f',
        'rawvideo',
        '-vcodec',
        'rawvideo',
        '-pix_fmt',
        'rgb24',
        '-s',
        f'{width}x{height}',
        '-r',
        str(fps),
        '-i',
        '-',
        '-an',
        '-c:v',
        'libx264',
        '-preset',
        'medium',
        '-crf',
        str(crf),
        '-b:v',
        bitrate,
        '-maxrate',
        maxrate,
        '-bufsize',
        bufsize,
        '-pix_fmt',
        'yuv420p',
        '-movflags',
        '+faststart',
        str(output_path),
    ]


def render_carousel_video(
    image_paths: Sequence[str | Path],
    output_path: str | Path,
    *,
    size: int = DEFAULT_SIZE,
    width: int | None = None,
    height: int | None = None,
    fps: int = DEFAULT_FPS,
    crf: int = DEFAULT_CRF,
    bitrate: str = DEFAULT_BITRATE,
    hold_sec: float = DEFAULT_HOLD_SEC,
    transition_sec: float = DEFAULT_TRANSITION_SEC,
    caption: str = '',
    font_override: str | Path | None = None,
    ffmpeg_override: str | None = None,
    preview_frame_path: str | Path | None = None,
) -> dict[str, object]:
    """Render a silent MP4; explicit width/height override square size."""
    _require_pillow()
    if not image_paths:
        raise ValueError('at least one input image is required')

    width, height = _canvas_dimensions(size, width, height)
    font_path = discover_cjk_font(font_override)
    ffmpeg_bin = find_ffmpeg(ffmpeg_override)
    out = Path(output_path)
    cmd = build_ffmpeg_command(
        ffmpeg_bin,
        out,
        width=width,
        height=height,
        fps=fps,
        crf=crf,
        bitrate=bitrate,
    )
    cards = [
        prepare_card_image(
            src,
            width=width,
            height=height,
            caption=caption,
            font_path=font_path,
        )
        for src in image_paths
    ]
    out.parent.mkdir(parents=True, exist_ok=True)

    stderr_chunks: list[bytes] = []

    def _drain_stderr(stream) -> None:
        stderr_chunks.append(stream.read())

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    reader = threading.Thread(
        target=_drain_stderr, args=(proc.stderr,), daemon=True
    )
    reader.start()

    frame_count = 0
    try:
        assert proc.stdin is not None
        for idx, frame in enumerate(
            iter_carousel_frames(
                cards,
                width=width,
                height=height,
                fps=fps,
                hold_sec=hold_sec,
                transition_sec=transition_sec,
            )
        ):
            if idx == 0 and preview_frame_path:
                preview_p = Path(preview_frame_path)
                preview_p.parent.mkdir(parents=True, exist_ok=True)
                frame.save(preview_p)
            proc.stdin.write(frame.tobytes())
            frame_count += 1
    except BrokenPipeError:
        pass
    finally:
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except BrokenPipeError:
            pass
        finally:
            returncode = proc.wait()
            reader.join(timeout=5)
            if proc.stderr is not None:
                proc.stderr.close()

    stderr_text = b''.join(stderr_chunks).decode('utf-8', errors='replace')
    if returncode != 0:
        raise RuntimeError(
            f'ffmpeg exited with code {returncode}: {stderr_text.strip()}'
        )

    return {
        'output': str(out),
        'size': f'{width}x{height}',
        'fps': fps,
        'crf': crf,
        'bitrate': bitrate,
        'frames': frame_count,
        'duration_sec': round(frame_count / fps, 2),
        'font': str(font_path) if font_path else 'default',
        'ffmpeg': ffmpeg_bin,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(
        description='Generate a CRF17 2.5M Taobao product carousel MP4.'
    )
    parser.add_argument('images', nargs='*', help='input product image paths')
    parser.add_argument('-o', '--output', default='', help='output .mp4 path')
    parser.add_argument(
        '--size', type=int, default=DEFAULT_SIZE, help='square canvas size'
    )
    parser.add_argument('--width', type=int, help='canvas width (with --height)')
    parser.add_argument('--height', type=int, help='canvas height (with --width)')
    parser.add_argument('--fps', type=int, default=DEFAULT_FPS)
    parser.add_argument('--crf', type=int, default=DEFAULT_CRF)
    parser.add_argument('--bitrate', default=DEFAULT_BITRATE)
    parser.add_argument('--hold-sec', type=float, default=DEFAULT_HOLD_SEC)
    parser.add_argument(
        '--transition-sec', type=float, default=DEFAULT_TRANSITION_SEC
    )
    parser.add_argument('--caption', default='')
    parser.add_argument('--font', default=None, help='explicit CJK font path')
    parser.add_argument('--ffmpeg', default=None, help='explicit ffmpeg path')
    parser.add_argument('--preview-frame', default=None)
    parser.add_argument(
        '--check-env',
        action='store_true',
        help='report discovered ffmpeg, CJK font, and Pillow availability',
    )
    args = parser.parse_args(argv)

    if args.check_env:
        font_path = discover_cjk_font(args.font)
        try:
            ffmpeg_bin = find_ffmpeg(args.ffmpeg)
        except FileNotFoundError as exc:
            ffmpeg_bin = f'MISSING ({exc})'
        info = {
            'platform': sys.platform,
            'pillow': Image is not None,
            'ffmpeg': ffmpeg_bin,
            'cjk_font': str(font_path) if font_path else None,
        }
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return (
            0
            if (Image is not None and not ffmpeg_bin.startswith('MISSING'))
            else 1
        )

    if not args.images or not args.output:
        parser.error('images and -o/--output are required unless --check-env')
    try:
        width, height = _canvas_dimensions(args.size, args.width, args.height)
    except ValueError as exc:
        parser.error(str(exc))
    if width % 2 or height % 2:
        parser.error('yuv420p requires even canvas dimensions')

    res = render_carousel_video(
        args.images,
        args.output,
        width=width,
        height=height,
        fps=args.fps,
        crf=args.crf,
        bitrate=args.bitrate,
        hold_sec=args.hold_sec,
        transition_sec=args.transition_sec,
        caption=args.caption,
        font_override=args.font,
        ffmpeg_override=args.ffmpeg,
        preview_frame_path=args.preview_frame,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
