"""Lazy loader for the ported e-commerce image/video prompt assets."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

_PROMPT_DIR = Path(__file__).resolve().parents[1] / 'prompts'
_PROMPT_FILES = {
    'stage4_unified': 'ecommerce_stage4_prompt_unified.md',
    'muse_9image_reverse': 'ecommerce_muse_9image_reverse.md',
    'muse_shot_locked_dialogue': 'ecommerce_muse_shot_locked_dialogue.md',
}

# Image-generation assets, not video-script modes: these describe a picture
# to draw, so feeding them to the storyboard chat contract produces nothing.
_IMAGE_PROMPT_FILES = {
    'character_asset_sheet': 'ecommerce_character_asset_sheet.md',
}


def _read_prompt(filename: str) -> str:
    return (_PROMPT_DIR / filename).read_text(encoding='utf-8').strip()


@lru_cache(maxsize=len(_PROMPT_FILES))
def load_creative_prompt(name: str) -> str:
    """Load one whitelisted prompt once, without module-import side effects."""
    try:
        filename = _PROMPT_FILES[name]
    except KeyError as exc:
        raise KeyError(f'unknown creative prompt: {name}') from exc
    return _read_prompt(filename)


def available_creative_prompts() -> tuple[str, ...]:
    return tuple(_PROMPT_FILES)


@lru_cache(maxsize=len(_IMAGE_PROMPT_FILES))
def load_image_prompt(name: str) -> str:
    """Load a ported image-generation prompt asset by key."""
    try:
        filename = _IMAGE_PROMPT_FILES[name]
    except KeyError as exc:
        raise KeyError(f'unknown image prompt: {name}') from exc
    return _read_prompt(filename)


def available_image_prompts() -> tuple[str, ...]:
    return tuple(_IMAGE_PROMPT_FILES)
