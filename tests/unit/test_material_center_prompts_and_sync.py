"""Offline unit tests for Material Center prompts, reviewer, and Qianniu sync."""

from __future__ import annotations

import io
import json
from pathlib import Path

from PIL import Image, ImageDraw
import pytest

from app import vision
from app.main_3_4.ai_generator_prompts import AUTO_BRIEF_INSTRUCTION
from app.main_3_4.state import AIOutcome
from app.material_center import prompts as mc_prompts, qianniu_sync, reviewer
from app.material_center.spec import COPY_FIELD_LIMITS, MaterialType

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _isolated_vision(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.delenv('MAGPIE_API_KEY', raising=False)
    monkeypatch.delenv('MAGPIE_BASE_URL', raising=False)


def _png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def test_material_brief_instructions_forbid_promotional_text_unlike_main_3_4() -> (
    None
):
    white_instr = mc_prompts.instruction_for_material(MaterialType.WHITE_BG)
    scene_instr = mc_prompts.instruction_for_material(MaterialType.SCENE)
    # Main 3:4 preserves copy; white_bg/scene must strip promotional text.
    assert (
        'Never ask to remove or rewrite existing text' in AUTO_BRIEF_INSTRUCTION
    )
    assert 'Never ask to remove or rewrite existing text' not in white_instr
    assert 'pure solid white' in white_instr.lower()
    assert 'human' in white_instr.lower()
    assert 'original packaging print' in white_instr.lower()
    assert 'added text' in white_instr.lower()
    assert 'collage' in scene_instr.lower()
    for kind, ratio, recommended, minimum in (
        ('white_bg', '3:4', '1440×1440', '750×750'),
        ('transparent', '1:1', '1440×1440', '750×750'),
        ('scene', '3:4', '1440×1920', '750×1000'),
    ):
        prompt = mc_prompts.instruction_for_material(kind, target_aspect=ratio)
        assert recommended in prompt and minimum in prompt and '≤3MB' in prompt


@pytest.mark.asyncio
async def test_generate_copy_draft_enforces_exact_qianniu_char_limits() -> None:
    class _FakeResp:
        status_code = 200

        def json(self):
            return {
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                {
                                    'sell_point_1': '水光镜面保湿精华护唇油十三字测试超长',
                                    'sell_point_2': '轻盈不粘腻修护唇纹',
                                    'short_title': '水光镜面保湿护唇精华油超长',
                                    'item_title_8': '水光保湿护唇精华油',
                                    'recommend_reason': '日常素颜提亮显嫩必入超长',
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }

    class _FakeClient:
        async def post(self, *_args, **_kwargs):
            return _FakeResp()

    draft = await mc_prompts.generate_copy_draft(
        title='Sample Skincare Serum',
        reference_image_bytes=[
            _png_bytes(Image.new('RGB', (400, 400), (240, 200, 210)))
        ],
        client=_FakeClient(),
        base_url='https://example.com',
        api_key='test-key',
        model='auto/qwen4-max',
    )
    for key, limit in COPY_FIELD_LIMITS.items():
        val = getattr(draft, key)
        assert isinstance(val, str) and len(val) > 0
        assert len(val) <= limit


def test_parse_seller_material_row_extracts_images_copy_and_status() -> None:
    sample_payload = {
        'data': {
            'currentPage': 1,
            'pageSize': 10,
            'total': 1,
            'data': [
                {
                    'domainInfo': {
                        'domainId': '100000000001',
                        'info': {
                            'itemId': '100000000001',
                            'itemName': 'Sample Skincare Serum',
                            'itemStatusName': '仓库中',
                            'itemPic': 'https://img.alicdn.com/example/main1.jpg',
                            'price': '19.9',
                        },
                    },
                    'material': [
                        {
                            'title': '统一素材中心-文本提报-隐藏',
                            'formVOList': [
                                {
                                    'form': {
                                        'items': [
                                            {
                                                'name': 'sellPoint1',
                                                'title': '卖点1',
                                                'defaultValue': '轻薄滋润',
                                                'componentProps': {},
                                            },
                                            {
                                                'name': 'itemTitle8',
                                                'title': '宝贝名称',
                                                'defaultValue': '',
                                                'componentProps': {},
                                            },
                                        ]
                                    }
                                }
                            ],
                        },
                        {
                            'title': '主图',
                            'formVOList': [
                                {
                                    'form': {
                                        'items': [
                                            {
                                                'name': 'itemPic',
                                                'title': '主图',
                                                'defaultValue': {
                                                    'count': 10,
                                                    'cover': 'https://img.alicdn.com/example/main1.jpg',
                                                },
                                                'componentProps': {},
                                            }
                                        ]
                                    }
                                }
                            ],
                        },
                        {
                            'title': '白底图',
                            'formVOList': [
                                {
                                    'form': {
                                        'items': [
                                            {
                                                'name': 'itemWhiteImg',
                                                'title': '白底图',
                                                'defaultValue': None,
                                                'componentProps': {
                                                    'materialStatusName': '待补充',
                                                },
                                            }
                                        ]
                                    }
                                }
                            ],
                        },
                        {
                            'title': '透明图',
                            'formVOList': [
                                {
                                    'form': {
                                        'items': [
                                            {
                                                'name': 'sc_item_img_800_800_transparent',
                                                'title': '透明图',
                                                'defaultValue': {
                                                    'url': 'https://img.alicdn.com/example/t.png'
                                                },
                                                'componentProps': {
                                                    'materialStatusName': '审核驳回',
                                                    'urgeAuditInfo': '边缘有白边',
                                                },
                                            }
                                        ]
                                    }
                                }
                            ],
                        },
                    ],
                }
            ],
        }
    }

    parsed = qianniu_sync.parse_material_center_page(sample_payload, page=1)
    assert parsed.total == 1
    row = parsed.items[0]
    assert row.item_id == '100000000001'
    assert row.shelf_status == 'in_stock'
    assert row.qianniu_assets['main_count'] == 10
    assert row.qianniu_assets['white_bg']['url'] is None
    assert (
        row.qianniu_assets['transparent']['url']
        == 'https://img.alicdn.com/example/t.png'
    )
    assert row.qianniu_assets['transparent']['status'] == '审核驳回'
    assert row.qianniu_assets['copy_fields']['sell_point_1'] == '轻薄滋润'
    assert row.qianniu_assets['copy_fields']['item_title_8'] == ''


@pytest.mark.asyncio
async def test_material_reviewer_rejects_missing_alpha_and_fails_closed_when_blind(
    tmp_path: Path,
) -> None:
    opaque = Image.new('RGB', (800, 800), (255, 255, 255))
    ImageDraw.Draw(opaque).rectangle((200, 200, 600, 600), fill=(160, 80, 90))
    opaque_path = tmp_path / 'fake_transparent.png'
    opaque_path.write_bytes(_png_bytes(opaque))

    res_opaque = await reviewer.review_material_candidate(
        item_id='100000000001',
        title='Sample Skincare Serum',
        material_type=MaterialType.TRANSPARENT,
        candidate_path=opaque_path,
        reference_images=[],
        vision_reviewer=None,
    )
    assert res_opaque.verdict == AIOutcome.REJECT
    assert 'missing_alpha_channel' in res_opaque.reasons

    # Valid pure-white white_bg with a blind vision reviewer must yield NEEDS_HUMAN, never PASS.
    white_path = tmp_path / 'white.jpg'
    opaque.save(white_path, format='JPEG')

    class _BlindClient:
        async def post(self, *_args, **_kwargs):
            class _R:
                status_code = 200

                def json(self_inner):
                    return {
                        'usage': {'prompt_tokens': 40},
                        'choices': [
                            {'message': {'content': '{"verdict":"pass"}'}}
                        ],
                    }

            return _R()

    res_blind = await reviewer.review_material_candidate(
        item_id='100000000001',
        title='Sample Skincare Serum',
        material_type=MaterialType.WHITE_BG,
        candidate_path=white_path,
        reference_images=[],
        model='auto/gemini-4-hydrogen',
        client=_BlindClient(),
        base_url='https://example.com',
        api_key='k',
    )
    assert res_blind.verdict == AIOutcome.NEEDS_HUMAN
    assert 'image_not_ingested' in res_blind.reasons
