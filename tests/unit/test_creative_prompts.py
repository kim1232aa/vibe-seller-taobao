"""Verify the ported e-commerce prompt assets are packaged and loadable."""

from __future__ import annotations

import pytest

from app.main_3_4.creative_prompts import (
    available_creative_prompts,
    available_image_prompts,
    load_creative_prompt,
    load_image_prompt,
)

pytestmark = pytest.mark.unit


def test_registered_prompt_assets_load():
    assert set(available_creative_prompts()) == {
        'stage4_unified',
        'muse_9image_reverse',
        'muse_shot_locked_dialogue',
    }
    for name in available_creative_prompts():
        assert len(load_creative_prompt(name)) > 100


def test_prompt_content_preserves_key_constraints():
    stage4 = load_creative_prompt('stage4_unified')
    assert 'Shot on iPhone 17 Pro Max' in stage4
    assert '严禁具体描写人物衣着发型' in stage4
    assert 'mid-action' in stage4

    muse = load_creative_prompt('muse_9image_reverse')
    assert '3 sequential segment turns' in muse
    assert 'NEVER' in muse

    locked = load_creative_prompt('muse_shot_locked_dialogue')
    assert 'visualAnchors' in locked
    assert '台词是剧情与动作的依据' in locked


def test_unknown_or_retired_prompt_is_rejected():
    with pytest.raises(KeyError):
        load_creative_prompt('character_asset_sheet')
    with pytest.raises(KeyError):
        load_creative_prompt('not_registered')


def test_character_asset_sheet_survives_as_an_image_prompt():
    """The model three-view sheet is a draw-this-picture asset, not a mode.

    It stays loadable so the ported asset is not lost, while the storyboard
    mode list keeps rejecting it (feeding it there produces no picture).
    """
    assert available_image_prompts() == ('character_asset_sheet',)
    sheet = load_image_prompt('character_asset_sheet')
    assert len(sheet) > 100
    assert '9:16' in sheet
    with pytest.raises(KeyError):
        load_image_prompt('not_registered')
