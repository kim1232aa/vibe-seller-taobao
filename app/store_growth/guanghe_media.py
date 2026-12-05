"""Cross-platform 1440x1440 PIL knowledge-card renderer and bundle exporter.

Implements ``09-guanghe-review-lessons.md`` §4:
  - Canvas ``1440x1440``, pure white background, rounded light-gray panel
    ``(72, 72, 1368, 1368)`` with ``radius=28`` and ``fill=(247, 249, 252)``.
  - Cross-platform CJK font discovery via ``video_carousel.discover_cjk_font``.
  - Three-state semantic colors (green = 适用, orange = 谨慎, red = 禁用).
  - Bottom objective disclaimer: ``基于通用工况整理，特殊介质请结合实测综合判断``.
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache
import importlib.util
from io import BytesIO
import json
from pathlib import Path
from typing import Any
import zipfile

from PIL import Image, ImageDraw, ImageFont

from app.store_growth.errors import StoreGrowthError

CARD_SIZE = 1440
CARD_PANEL_BOX = (72, 72, 1368, 1368)
CARD_PANEL_RADIUS = 28
CARD_PANEL_FILL = (247, 249, 252)
DISCLAIMER_TEXT = '基于通用工况整理，特殊介质请结合实测综合判断'

_TONE_COLORS: dict[str, tuple[int, int, int]] = {
    'good': (22, 163, 74),
    'caution': (217, 119, 6),
    'avoid': (220, 38, 38),
    'neutral': (37, 99, 235),
}
_TONE_LABELS: dict[str, str] = {
    'good': '适用',
    'caution': '谨慎',
    'avoid': '禁用',
    'neutral': '要点',
}

_VIDEO_CAROUSEL_PATH = (
    Path(__file__).resolve().parents[1]
    / 'skills_v2'
    / 'qianniu-growth'
    / 'scripts'
    / 'video_carousel.py'
)


@lru_cache(maxsize=1)
def _video_carousel():
    spec = importlib.util.spec_from_file_location(
        'store_growth_video_carousel', _VIDEO_CAROUSEL_PATH
    )
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def discover_cjk_font(font_override: str | Path | None = None) -> Path | None:
    """Reuse ``video_carousel.discover_cjk_font`` across macOS/Win/Linux."""
    mod = _video_carousel()
    if mod is None:
        return None
    try:
        return mod.discover_cjk_font(font_override)
    except FileNotFoundError as exc:
        raise StoreGrowthError(
            'font_not_found', f'指定字体不存在：{exc}', status_code=400
        ) from exc


def _load_font(font_path: Path | None, size: int):
    if font_path is not None:
        try:
            return ImageFont.truetype(str(font_path), size)
        except OSError:
            pass
    return ImageFont.load_default()


def _wrap_text(
    draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: int
) -> list[str]:
    lines: list[str] = []
    for raw_para in (text or '').splitlines():
        para = raw_para.strip()
        if not para:
            continue
        buf = ''
        for ch in para:
            candidate = buf + ch
            bbox = draw.textbbox((0, 0), candidate, font=font)
            if bbox[2] - bbox[0] <= max_width or not buf:
                buf = candidate
            else:
                lines.append(buf)
                buf = ch
        if buf:
            lines.append(buf)
    return lines


def safe_card_path(growth_root: Path, draft_id: str) -> Path:
    """Resolve ``<growth_root>/cards/<draft_id>.jpg`` with traversal guard."""
    clean_id = ''.join(ch for ch in draft_id if ch.isalnum() or ch in ('-', '_'))
    if not clean_id or clean_id != draft_id:
        raise StoreGrowthError(
            'invalid_draft_id', '草稿编号格式无效', status_code=400
        )
    cards_dir = (growth_root / 'cards').resolve()
    target = (cards_dir / f'{clean_id}.jpg').resolve()
    if not target.is_relative_to(cards_dir):
        raise StoreGrowthError(
            'invalid_path', '知识卡片路径越界', status_code=400
        )
    return target


def render_knowledge_card(
    *,
    title: str,
    topic_label: str,
    points: Sequence[dict[str, str]],
    output_path: Path,
    font_override: str | Path | None = None,
) -> dict[str, Any]:
    """Render a clean 1440x1440 white-ground knowledge diagram JPEG."""
    font_path = discover_cjk_font(font_override)
    title_font = _load_font(font_path, 52)
    badge_font = _load_font(font_path, 28)
    head_font = _load_font(font_path, 34)
    body_font = _load_font(font_path, 28)
    footer_font = _load_font(font_path, 24)

    img = Image.new('RGB', (CARD_SIZE, CARD_SIZE), 'white')
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        CARD_PANEL_BOX, radius=CARD_PANEL_RADIUS, fill=CARD_PANEL_FILL
    )

    x_left = 128
    x_right = 1312
    max_text_w = x_right - x_left

    # Topic badge
    badge_text = topic_label.strip() or '选型科普'
    draw.rounded_rectangle((x_left, 118, x_left + 210, 170), radius=12, fill=(37, 99, 235))
    draw.text((x_left + 22, 128), badge_text[:10], fill=(255, 255, 255), font=badge_font)

    # Title
    y = 200
    for line in _wrap_text(draw, title.strip() or '选型知识图卡', title_font, max_text_w)[:2]:
        draw.text((x_left, y), line, fill=(17, 24, 39), font=title_font)
        y += 66
    y += 16
    draw.line((x_left, y, x_right, y), fill=(203, 213, 225), width=2)
    y += 32

    # Structured numbered/tone cards
    max_y = 1245
    items = list(points)[:6]
    if not items:
        items = [{'label': '核心要点', 'detail': title.strip() or '请补充结构化知识要点', 'tone': 'neutral'}]

    for idx, row in enumerate(items, start=1):
        if y >= max_y - 120:
            break
        tone = str(row.get('tone') or 'neutral').lower()
        accent = _TONE_COLORS.get(tone, _TONE_COLORS['neutral'])
        tone_tag = _TONE_LABELS.get(tone, '要点')
        label = str(row.get('label') or f'要点 {idx}').strip()
        detail = str(row.get('detail') or '').strip()
        detail_lines = _wrap_text(draw, detail, body_font, max_text_w - 64)[:2]
        card_h = 84 + max(1, len(detail_lines)) * 38
        if y + card_h > max_y:
            break

        draw.rounded_rectangle(
            (x_left, y, x_right, y + card_h),
            radius=18,
            fill=(255, 255, 255),
            outline=(226, 232, 240),
            width=2,
        )
        draw.rounded_rectangle(
            (x_left, y, x_left + 12, y + card_h), radius=6, fill=accent
        )
        draw.text(
            (x_left + 32, y + 20),
            f'{idx}. [{tone_tag}] {label[:28]}',
            fill=accent,
            font=head_font,
        )
        line_y = y + 68
        for d_line in detail_lines:
            draw.text((x_left + 32, line_y), d_line, fill=(55, 65, 81), font=body_font)
            line_y += 38
        y += card_h + 22

    # Objective disclaimer at bottom
    draw.text(
        (x_left, 1300),
        DISCLAIMER_TEXT,
        fill=(107, 114, 128),
        font=footer_font,
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(output_path, format='JPEG', quality=93)
    return {
        'path': str(output_path),
        'width': CARD_SIZE,
        'height': CARD_SIZE,
        'font': str(font_path) if font_path else 'default',
        'disclaimer': DISCLAIMER_TEXT,
    }


def build_publish_bundle_zip(
    draft: dict[str, Any], *, card_path: Path | None
) -> bytes:
    """Create a ZIP containing pure-knowledge Markdown, checklist JSON & card."""
    buf = BytesIO()
    checklist = {
        'draft_id': draft['id'],
        'store_id': draft['store_id'],
        'topic_type': draft['topic_type'],
        'title': draft['title'],
        'associated_item_ids': draft.get('item_ids', []),
        'topics': draft.get('topics', []),
        'creator_declaration': draft.get('creator_declaration', '个人观点，仅供参考'),
        'publish_mode': '立即发布（提交前核对定时开关未误选）',
        'pc_guanghe_note': (
            'PC 端光合 2.0 对已发布图文无编辑入口，提交前务必当场核对标题/正文/挂品三要素。'
        ),
        'lint': draft.get('lint', {}),
    }
    md_text = (
        f"# {draft['title']}\n\n"
        f"- 选题分类：{draft['topic_label']}\n"
        f"- 关联商品 ID：{', '.join(draft.get('item_ids', [])) or '（待补）'}\n"
        f"- 创作者声明：{draft.get('creator_declaration', '个人观点，仅供参考')}\n\n"
        f"## 纯知识正文（{len(draft.get('body', ''))}/1000 字）\n\n"
        f"{draft.get('body', '')}\n"
    )
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('draft.md', md_text.encode('utf-8'))
        zf.writestr(
            'checklist.json',
            json.dumps(checklist, ensure_ascii=False, indent=2).encode('utf-8'),
        )
        if card_path is not None and card_path.is_file():
            zf.write(card_path, arcname='knowledge_card.jpg')
    return buf.getvalue()
