"""Post-process AI renders with real CJK text (ported from OneMix_Fusion).

The image model is told to leave clean negative space; we then draw the actual
Chinese title/subtitle/tags with Pillow so no garbled glyphs are produced.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
import io
import logging
import os
from pathlib import Path
import re
from typing import Any

from PIL import Image, ImageDraw, ImageFont

TEXT_MODE_AUTO = 'auto'
TEXT_MODE_NONE = 'none'
TEXT_MODE_OVERLAY = 'overlay'

_NO_TEXT_PATTERNS = (
    '不要任何文字',
    '不要文字',
    '无文字',
    '不加文字',
    '不要加字',
    '不要出现文字',
    'no text',
    'without text',
)

_OVERLAY_KEYWORDS = (
    '海报',
    '封面',
    '标题',
    '文案',
    '宣传图',
    '广告图',
    '活动图',
    '详情页',
    '菜单',
    '价目表',
    '说明图',
    '标语',
    'poster',
    'cover',
    'banner',
    'flyer',
    'headline',
    'slogan',
    'menu',
    'price list',
)

_TEXT_LINE_RE = re.compile(
    r'^\s*(标题|主标题|副标题|文案|标语|标签|卖点)\s*[:：]\s*(.+?)\s*$',
    re.MULTILINE,
)
_REMOVE_TEXT_LINE_RE = re.compile(
    r'^\s*(标题|主标题|副标题|文案|标语|标签|卖点)\s*[:：].*$',
    re.MULTILINE,
)
_DANGEROUS_AUTO_RE = re.compile(
    r'(¥|￥|\d+\s*元|价格|折|优惠|电话|手机|微信|网址|http|www\.|二维码|销量|第一|官方|正品|100%|保证|治愈|疗效|永久)',
    re.IGNORECASE,
)

_POSIX_FONT_CANDIDATES = (
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf',
    '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc',
    '/usr/share/fonts/truetype/arphic/ukai.ttc',
    '/System/Library/Fonts/PingFang.ttc',
    '/System/Library/Fonts/STHeiti Medium.ttc',
    '/Library/Fonts/Arial Unicode.ttf',
)

# Per-user font directories: macOS ~/Library/Fonts, Linux ~/.local/share/fonts
# and ~/.fonts. A user who installs a CJK face here has no system-wide copy.
_USER_FONT_DIRS = (
    Path('Library') / 'Fonts',
    Path('.local') / 'share' / 'fonts',
    Path('.fonts'),
)
_USER_FONT_NAMES = (
    'PingFang.ttc',
    'STHeiti Medium.ttc',
    'Arial Unicode.ttf',
    'msyh.ttc',
    'simhei.ttf',
    'NotoSansCJK-Regular.ttc',
    'NotoSansCJKsc-Regular.otf',
    'SourceHanSansSC-Regular.otf',
    'wqy-microhei.ttc',
)


def _normalize_text_mode(value: object) -> str:
    normalized = str(value or TEXT_MODE_AUTO).strip().lower()
    aliases = {
        'off': TEXT_MODE_NONE,
        'false': TEXT_MODE_NONE,
        '0': TEXT_MODE_NONE,
        'no': TEXT_MODE_NONE,
        'on': TEXT_MODE_OVERLAY,
        'true': TEXT_MODE_OVERLAY,
        '1': TEXT_MODE_OVERLAY,
        'force': TEXT_MODE_OVERLAY,
    }
    normalized = aliases.get(normalized, normalized)
    if normalized in {TEXT_MODE_AUTO, TEXT_MODE_NONE, TEXT_MODE_OVERLAY}:
        return normalized
    return TEXT_MODE_AUTO


def _contains_no_text_instruction(prompt: str) -> bool:
    lowered = prompt.lower()
    return any(pattern in lowered for pattern in _NO_TEXT_PATTERNS)


def _requests_overlay(prompt: str) -> bool:
    lowered = prompt.lower()
    return any(keyword in lowered for keyword in _OVERLAY_KEYWORDS)


def _clamp_text(value: str, limit: int) -> str:
    text = re.sub(r'\s+', ' ', str(value or '')).strip(' ，,。.;；')
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip(' ，,。.;；') + '…'


def _explicit_text_blocks(prompt: str) -> dict[str, Any]:
    result: dict[str, Any] = {'tags': []}
    for match in _TEXT_LINE_RE.finditer(prompt):
        key = match.group(1)
        value = match.group(2).strip()
        if not value:
            continue
        if key in {'标题', '主标题'} and not result.get('title'):
            result['title'] = _clamp_text(value, 16)
        elif key == '副标题' and not result.get('subtitle'):
            result['subtitle'] = _clamp_text(value, 28)
        elif key in {'文案', '标语'} and not result.get('subtitle'):
            result['subtitle'] = _clamp_text(value, 28)
        elif key in {'标签', '卖点'}:
            tags = result.setdefault('tags', [])
            parts = re.split(r'[/、,，\s]+', value)
            tags.extend(_clamp_text(part, 8) for part in parts if part.strip())
    quoted = re.search(r'《([^》]{2,16})》', prompt)
    if quoted and not result.get('title'):
        result['title'] = _clamp_text(quoted.group(1), 16)
    return result


def _safe_auto_copy(prompt: str) -> dict[str, Any]:
    copy = _auto_copy(prompt)
    for key in ('title', 'subtitle'):
        value = str(copy.get(key) or '')
        if _DANGEROUS_AUTO_RE.search(value):
            copy[key] = ''
    tags = copy.get('tags')
    if isinstance(tags, list):
        copy['tags'] = [t for t in tags if not _DANGEROUS_AUTO_RE.search(str(t))]
    return copy


def _auto_copy(prompt: str) -> dict[str, Any]:
    lowered = prompt.lower()
    if '足球' in prompt or '踢球' in prompt:
        return {'title': '热血开场', 'subtitle': '奔跑吧，少年', 'tags': ['运动', '青春', '活力']}
    if '咖啡' in prompt:
        return {'title': '今日咖啡', 'subtitle': '唤醒片刻灵感', 'tags': ['醇香', '日常', '质感']}
    if '香水' in prompt:
        return {'title': '清冷香气', 'subtitle': '留住这一刻的气息', 'tags': ['轻盈', '高级', '日常']}
    if '运动鞋' in prompt or '跑鞋' in prompt or '鞋' in prompt:
        return {'title': '轻盈开跑', 'subtitle': '释放每一步的活力', 'tags': ['舒适', '运动', '日常']}
    if '护肤' in prompt or '面霜' in prompt or '精华' in prompt:
        return {'title': '焕亮日常', 'subtitle': '留住清透好状态', 'tags': ['清爽', '细腻', '日常']}
    if '包' in prompt or '手袋' in prompt:
        return {'title': '随行质感', 'subtitle': '让日常更有型', 'tags': ['简约', '通勤', '高级']}
    if 'poster' in lowered or '海报' in prompt or '产品' in prompt:
        return {'title': '质感新风格', 'subtitle': '开启日常灵感', 'tags': ['简约', '质感', '日常']}
    return {'title': '视觉海报', 'subtitle': '记录这一刻的灵感', 'tags': ['简约', '清晰', '高级']}


def _build_text_blocks(prompt: str) -> list[dict[str, str]]:
    explicit = _explicit_text_blocks(prompt)
    auto = _safe_auto_copy(prompt)
    title = str(explicit.get('title') or auto.get('title') or '').strip()
    subtitle = str(explicit.get('subtitle') or auto.get('subtitle') or '').strip()
    tags_raw = explicit.get('tags')
    tags = tags_raw if isinstance(tags_raw, list) and tags_raw else auto.get('tags')
    blocks: list[dict[str, str]] = []
    if title:
        blocks.append({'type': 'title', 'text': _clamp_text(title, 16)})
    if subtitle:
        blocks.append({'type': 'subtitle', 'text': _clamp_text(subtitle, 28)})
    if isinstance(tags, list) and tags:
        clean_tags = [_clamp_text(str(t), 8) for t in tags if str(t).strip()]
        clean_tags = [t for t in clean_tags if t][:3]
        if clean_tags:
            blocks.append({'type': 'tags', 'text': ' / '.join(clean_tags)})
    return blocks


def strip_overlay_copy_lines(prompt: str) -> str:
    visual = _REMOVE_TEXT_LINE_RE.sub('', prompt)
    return re.sub(r'\n{3,}', '\n\n', visual).strip()


def build_no_text_visual_prompt(prompt: str) -> str:
    """Strip text lines and add the no-text / negative-space directive."""
    visual = strip_overlay_copy_lines(prompt)
    if not visual:
        visual = '生成一张高级、干净、有留白的视觉海报底图。'
    return (
        f'{visual}\n\n'
        '本图将由程序后期叠加真实文字。请只生成无文字视觉底图：'
        '不要生成任何文字、标题、编号、标签、文案、小字、logo、水印、伪文字或类似字形；'
        '保留干净留白或简洁信息区，方便后期叠加真实中文。'
    )


def build_text_overlay_plan(
    prompt: str,
    *,
    text_mode: object = TEXT_MODE_AUTO,
    has_reference_images: bool = False,
) -> dict[str, Any]:
    raw_prompt = str(prompt or '')
    normalized_mode = _normalize_text_mode(text_mode)
    if normalized_mode == TEXT_MODE_NONE or _contains_no_text_instruction(raw_prompt):
        return {'enabled': False, 'mode': TEXT_MODE_NONE, 'reason': 'disabled'}
    should_overlay = normalized_mode == TEXT_MODE_OVERLAY or _requests_overlay(
        raw_prompt
    )
    if not should_overlay:
        return {'enabled': False, 'mode': normalized_mode, 'reason': 'no_overlay_keyword'}
    blocks = _build_text_blocks(raw_prompt)
    if not blocks:
        return {'enabled': False, 'mode': normalized_mode, 'reason': 'no_text_blocks'}
    return {
        'enabled': True,
        'mode': normalized_mode,
        'reason': 'forced' if normalized_mode == TEXT_MODE_OVERLAY else 'keyword',
        'has_reference_images': bool(has_reference_images),
        'original_prompt': raw_prompt,
        'visual_prompt': build_no_text_visual_prompt(raw_prompt),
        'text_blocks': blocks,
    }


def find_cjk_font() -> str | None:
    candidates = list(_POSIX_FONT_CANDIDATES)
    windows_dir = os.environ.get('WINDIR') or os.environ.get('SYSTEMROOT')
    if windows_dir:
        fonts_dir = Path(windows_dir) / 'Fonts'
        candidates.extend(str(fonts_dir / name) for name in ('msyh.ttc', 'simhei.ttf'))
    local_app_data = os.environ.get('LOCALAPPDATA')
    if local_app_data:
        user_fonts = Path(local_app_data) / 'Microsoft' / 'Windows' / 'Fonts'
        candidates.extend(str(user_fonts / name) for name in ('msyh.ttc', 'simhei.ttf'))
    home = Path.home()
    candidates.extend(
        str(home / sub / name)
        for sub in _USER_FONT_DIRS
        for name in _USER_FONT_NAMES
    )
    for candidate in candidates:
        if Path(candidate).exists():
            return candidate
    return None


def _load_font(size: int) -> ImageFont.FreeTypeFont:
    path = find_cjk_font()
    if not path:
        raise RuntimeError('no CJK font available for text overlay')
    return ImageFont.truetype(path, size=size)


def _wrap_text(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int
) -> list[str]:
    if not text:
        return []
    lines: list[str] = []
    current = ''
    for char in text:
        candidate = current + char
        width = draw.textbbox((0, 0), candidate, font=font)[2]
        if width <= max_width or not current:
            current = candidate
            continue
        lines.append(current)
        current = char
    if current:
        lines.append(current)
    return lines[:3]


def apply_text_overlay(image_data: bytes, plan: dict[str, Any] | None) -> bytes:
    """Draw the plan's text blocks on a bottom gradient panel; return PNG bytes."""
    blocks = (plan or {}).get('text_blocks')
    if not isinstance(blocks, list) or not blocks:
        return image_data
    with Image.open(io.BytesIO(image_data)) as source:
        image = source.convert('RGBA')
    width, height = image.size
    if width < 240 or height < 240:
        return image_data

    overlay = Image.new('RGBA', image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    panel_height = max(int(height * 0.25), min(int(height * 0.36), 340))
    y0 = height - panel_height
    for offset in range(panel_height):
        alpha = int(188 * (offset / max(1, panel_height - 1)))
        draw.line([(0, y0 + offset), (width, y0 + offset)], fill=(0, 0, 0, alpha))

    margin_x = max(36, int(width * 0.07))
    max_text_width = width - margin_x * 2
    y = y0 + max(24, int(panel_height * 0.18))
    title_font = _load_font(max(28, min(72, int(width * 0.06))))
    subtitle_font = _load_font(max(18, min(38, int(width * 0.032))))
    tag_font = _load_font(max(15, min(28, int(width * 0.023))))

    composed = Image.alpha_composite(image, overlay)
    draw = ImageDraw.Draw(composed)
    for block in blocks:
        if not isinstance(block, dict):
            continue
        kind = str(block.get('type') or 'subtitle')
        text = str(block.get('text') or '').strip()
        if not text:
            continue
        if kind == 'title':
            font = title_font
            fill = (255, 255, 255, 255)
            line_gap = max(4, int(font.size * 0.16))
        elif kind == 'tags':
            font = tag_font
            fill = (226, 232, 240, 235)
            line_gap = max(3, int(font.size * 0.14))
        else:
            font = subtitle_font
            fill = (241, 245, 249, 245)
            line_gap = max(3, int(font.size * 0.14))
        for line in _wrap_text(draw, text, font, max_text_width):
            draw.text((margin_x, y), line, font=font, fill=fill)
            bbox = draw.textbbox((margin_x, y), line, font=font)
            y = bbox[3] + line_gap
        y += max(6, int(font.size * 0.22))

    out = io.BytesIO()
    composed.convert('RGB').save(out, format='PNG', optimize=True)
    return out.getvalue()


def overlay_text_on_image(
    image_data: bytes,
    *,
    title: str = '',
    subtitle: str = '',
    tags: list[str] | None = None,
) -> bytes:
    """Convenience helper: draw explicit title/subtitle/tags on an image."""
    blocks: list[dict[str, str]] = []
    if title.strip():
        blocks.append({'type': 'title', 'text': _clamp_text(title, 16)})
    if subtitle.strip():
        blocks.append({'type': 'subtitle', 'text': _clamp_text(subtitle, 28)})
    clean_tags = [_clamp_text(t, 8) for t in (tags or []) if t.strip()][:3]
    if clean_tags:
        blocks.append({'type': 'tags', 'text': ' / '.join(clean_tags)})
    return apply_text_overlay(image_data, {'text_blocks': blocks})


logger = logging.getLogger(__name__)


def _image_bytes_from_item(
    item: dict[str, Any], image_loader: Callable[[str], bytes] | None = None
) -> bytes | None:
    b64_json = str(item.get('b64_json') or '').strip()
    if b64_json:
        return base64.b64decode(b64_json)
    url = str(item.get('url') or '').strip()
    if not url:
        return None
    if url.startswith('data:image/'):
        try:
            return base64.b64decode(url.split(',', 1)[1])
        except (IndexError, ValueError):
            return None
    if image_loader is not None:
        return image_loader(url)
    return None


def apply_text_overlay_to_data(
    data: object,
    plan: dict[str, Any] | None,
    *,
    response_format: str = 'url',
    base_url: str | None = None,
    image_loader: Callable[[str], bytes] | None = None,
    image_saver: Callable[[bytes, str | None], str] | None = None,
) -> list[dict[str, Any]]:
    """Overlay each image result; a failed item keeps its original image."""
    if not isinstance(plan, dict) or not plan.get('enabled') or not isinstance(data, list):
        return data if isinstance(data, list) else []
    response_format = str(response_format or 'url').strip().lower()
    updated_items: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        updated = dict(item)
        try:
            image_bytes = _image_bytes_from_item(item, image_loader)
            if image_bytes:
                overlay_bytes = apply_text_overlay(image_bytes, plan)
                if image_saver is not None:
                    updated['url'] = image_saver(overlay_bytes, base_url)
                else:
                    encoded = base64.b64encode(overlay_bytes).decode('ascii')
                    updated['url'] = f'data:image/png;base64,{encoded}'
                if response_format == 'b64_json' or item.get('b64_json'):
                    updated['b64_json'] = base64.b64encode(overlay_bytes).decode('ascii')
                else:
                    updated.pop('b64_json', None)
                updated['text_overlay'] = {
                    'enabled': True,
                    'blocks': plan.get('text_blocks') or [],
                }
        except Exception as exc:  # noqa: BLE001
            logger.warning('image_text_overlay_failed: %s', exc)
        updated_items.append(updated)
    return updated_items


def apply_text_overlay_to_result(
    result: dict[str, Any],
    plan: dict[str, Any] | None,
    *,
    response_format: str = 'url',
    base_url: str | None = None,
    image_loader: Callable[[str], bytes] | None = None,
    image_saver: Callable[[bytes, str | None], str] | None = None,
) -> dict[str, Any]:
    if not isinstance(result, dict):
        return result
    data = result.get('data')
    if not isinstance(data, list):
        return result
    updated = dict(result)
    updated['data'] = apply_text_overlay_to_data(
        data,
        plan,
        response_format=response_format,
        base_url=base_url,
        image_loader=image_loader,
        image_saver=image_saver,
    )
    return updated
