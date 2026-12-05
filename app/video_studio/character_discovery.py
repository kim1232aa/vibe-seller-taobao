"""Character discovery & deduplication from reverse tables or scripts."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx

from app.main_3_4.llm_repair import FieldSpec, SchemaSpec, run_with_repair
from app.video_studio import (
    VideoStudioError,
    reverse_store,
    script_gateway,
    script_review,
    storage,
)
from app.video_studio.character_service import (
    MAX_CHARACTERS,
    build_character_sheet_prompt,
)
from app.video_studio.schemas import VideoProjectOut
from app.video_studio.workflow_schemas import (
    CharacterEthnicityLiteral,
    CharacterGenderLiteral,
    CharacterProfile,
    CharacterSheetBoardState,
    DiscoverCharactersRequest,
)

_DISCOVERY_PROMPT_PATH = (
    Path(__file__).resolve().parents[1]
    / 'prompts'
    / 'ecommerce_character_discovery.md'
)


def _infer_gender(text: str) -> CharacterGenderLiteral:
    low = text.lower()
    if (
        any(
            tok in text
            for tok in ('女性', '女生', '女孩', '女达人', '女主播', '小姐姐')
        )
        or 'female' in low
        or 'woman' in low
    ):
        return 'female'
    if (
        any(
            tok in text
            for tok in ('男性', '男生', '男达人', '男主播', '小哥哥')
        )
        or 'male' in low
        or 'man' in low
    ):
        return 'male'
    return 'female'


def _infer_ethnicity(text: str) -> CharacterEthnicityLiteral:
    low = text.lower()
    if '非裔' in text or 'african' in low:
        return 'african'
    if '拉美' in text or 'latino' in low or 'hispanic' in low:
        return 'latino'
    if '欧洲' in text or 'european' in low:
        return 'european'
    if '美洲' in text or 'american' in low:
        return 'american'
    return 'asian'


def _extract_characters_deterministic(
    proj: VideoProjectOut,
    reverse_state: Any,
) -> tuple[list[CharacterProfile], str]:
    now = storage.now_iso()
    candidates: list[dict[str, str]] = []
    if reverse_state and reverse_state.stage1:
        base_rows = reverse_state.stage1.tables.get('基础设定') or []
        base_map = {
            str(r.get('字段') or ''): str(r.get('内容') or '')
            for r in base_rows
            if isinstance(r, dict)
        }
        c1 = base_map.get('角色1特征', '').strip()
        c_other = base_map.get('其他角色特征', '').strip()
        comp = base_map.get('人物构成', '').strip()
        if c1 and c1 != '无':
            candidates.append({
                'name': '角色1·主出镜达人',
                'role_type': (
                    '主出镜达人' if '仅手' not in comp else '手部/局部展示角色'
                ),
                'desc': (
                    f'参考结构定位（{comp or "单人"}）：{c1[:160]}；'
                    '重构为虚拟合成成年电商达人，日常简约服饰。'
                ),
            })
        if c_other and c_other != '无':
            candidates.append({
                'name': '角色2·互动配角',
                'role_type': '互动/对比角色',
                'desc': (
                    f'参考结构配角：{c_other[:160]}；'
                    '重构为虚拟合成成年角色，避免真实肖像。'
                ),
            })
        seen_speakers: set[str] = set()
        for sent in reverse_state.stage1.tables.get('逐句脚本') or []:
            if not isinstance(sent, dict):
                continue
            spk = str(sent.get('说话人/声音来源') or '').strip()
            if not spk or spk in ('无', '旁白') or spk in seen_speakers:
                continue
            seen_speakers.add(spk)
            if len(candidates) < MAX_CHARACTERS and len(seen_speakers) > len(
                candidates
            ):
                candidates.append({
                    'name': f'角色{len(candidates) + 1}·{spk[:16]}',
                    'role_type': '口播/画外角色',
                    'desc': (
                        f'承接「{spk}」口播角色功能，虚拟合成成年电商人物，'
                        '形象与商品使用场景匹配。'
                    ),
                })

    if not candidates:
        prod = proj.product_name or proj.title
        candidates.append({
            'name': '角色1·主出镜达人',
            'role_type': (
                '主出镜达人' if proj.has_spoken_line else '手部展示角色'
            ),
            'desc': (
                f'面向「{prod}」淘宝主图展示的虚拟合成成年达人，气质亲和自然，'
                f'穿着日常简约上衣，适配 {proj.style}。'
            ),
        })

    profiles: list[CharacterProfile] = []
    for idx, item in enumerate(candidates[:MAX_CHARACTERS], start=1):
        desc = item['desc']
        prof = CharacterProfile(
            char_id=f'char_{idx}',
            name=item['name'][:40],
            gender=_infer_gender(desc),
            ethnicity=_infer_ethnicity(desc),
            age_range='25-32岁',
            role_type=item['role_type'][:32],
            description=desc[:400],
            updated_at=now,
        )
        profiles.append(
            prof.model_copy(
                update={'prompt_preview': build_character_sheet_prompt(prof)}
            )
        )
    src_label = '逆向四表与' if reverse_state and reverse_state.stage1 else ''
    note = (
        f'已从{src_label}项目脚本归并出 {len(profiles)} 个虚拟/合成角色槽位'
        '（上限 4 人）'
    )
    return profiles, note


def _discovery_schema() -> SchemaSpec:
    char_schema = SchemaSpec(
        root_type='object',
        allow_additional_fields=False,
        fields=(
            FieldSpec('char_id', 'str', required=True, non_empty=True),
            FieldSpec(
                'name', 'str', required=True, non_empty=True, max_length=60
            ),
            FieldSpec(
                'gender',
                'str',
                required=True,
                enum=('female', 'male', 'unspecified'),
            ),
            FieldSpec(
                'ethnicity',
                'str',
                required=True,
                enum=(
                    'asian',
                    'european',
                    'american',
                    'african',
                    'latino',
                    'unspecified',
                ),
            ),
            FieldSpec('age_range', 'str', required=True, non_empty=True),
            FieldSpec('role_type', 'str', required=True, non_empty=True),
            FieldSpec(
                'description',
                'str',
                required=True,
                non_empty=True,
                max_length=500,
            ),
        ),
    )
    return SchemaSpec(
        description='角色发现归并合同（1~4名虚拟合成角色）',
        root_type='object',
        allow_additional_fields=False,
        fields=(
            FieldSpec('discovery_notes', 'str', required=True, non_empty=True),
            FieldSpec(
                'characters',
                'list',
                required=True,
                min_length=1,
                max_length=MAX_CHARACTERS,
                item_schema=char_schema,
            ),
        ),
    )


def _merge_preserving_existing_sheets(
    discovered: list[CharacterProfile],
    existing: list[CharacterProfile],
) -> list[CharacterProfile]:
    by_id = {c.char_id: c for c in existing}
    merged: list[CharacterProfile] = []
    for item in discovered[:MAX_CHARACTERS]:
        prev = by_id.get(item.char_id)
        if prev and prev.sheet_rel_path:
            item = item.model_copy(
                update={
                    'source_origin': prev.source_origin,
                    'sheet_rel_path': prev.sheet_rel_path,
                    'model_used': prev.model_used,
                    'width': prev.width,
                    'height': prev.height,
                    'size_bytes': prev.size_bytes,
                }
            )
        merged.append(item)
    return merged


async def discover_characters(
    project_id: str,
    req: DiscoverCharactersRequest,
    *,
    client: httpx.AsyncClient | None = None,
) -> VideoProjectOut:
    """Discover & deduplicate up to 4 synthetic character slots."""
    proj = await asyncio.to_thread(storage.get_project_sync, project_id)
    try:
        reverse_state = await asyncio.to_thread(
            reverse_store.get_state_sync, project_id
        )
    except VideoStudioError:
        reverse_state = None

    model_used: str | None = None
    if not req.use_ai:
        profiles, notes = _extract_characters_deterministic(proj, reverse_state)
    else:
        chosen, base_url, keys, gw_model = await asyncio.to_thread(
            script_gateway.resolve_script_gateway_bundle, req.model
        )
        base_prompt = await asyncio.to_thread(
            _DISCOVERY_PROMPT_PATH.read_text, encoding='utf-8'
        )
        context = {
            'product_name': proj.product_name or proj.title,
            'style': proj.style,
            'has_spoken_line': proj.has_spoken_line,
            'shots': [
                {
                    'shot_id': s.shot_id,
                    'visual_prompt': s.visual_prompt,
                    'spoken_line': s.spoken_line,
                }
                for s in proj.script.shots[:9]
            ],
            'stage1_base': (
                reverse_state.stage1.tables.get('基础设定', [])
                if reverse_state and reverse_state.stage1
                else []
            ),
        }
        prompt = (
            f'{base_prompt}\n\n【待归并工程上下文】\n'
            f'{json.dumps(context, ensure_ascii=False)}'
        )

        async def _call(next_prompt: str) -> str:
            return await script_review.invoke_gateway_text(
                base_url=base_url,
                keys=keys,
                gateway_model=gw_model,
                prompt_str=next_prompt,
                client=client,
            )

        outcome = await run_with_repair(
            prompt, _discovery_schema(), _call, max_rounds=2
        )
        if not outcome.ok or not isinstance(outcome.data, dict):
            raise VideoStudioError(
                'INVALID_MODEL_OUTPUT',
                f'角色发现结构化校验失败：{outcome.error_summary}',
                status_code=502,
            )
        now = storage.now_iso()
        profiles = []
        for idx, raw in enumerate(
            (outcome.data.get('characters') or [])[:MAX_CHARACTERS], start=1
        ):
            prof = CharacterProfile(
                char_id=f'char_{idx}',
                name=str(raw['name']).strip(),
                gender=raw['gender'],
                ethnicity=raw['ethnicity'],
                age_range=str(raw['age_range']).strip(),
                role_type=str(raw['role_type']).strip(),
                description=str(raw['description']).strip(),
                updated_at=now,
            )
            profiles.append(
                prof.model_copy(
                    update={
                        'prompt_preview': build_character_sheet_prompt(prof)
                    }
                )
            )
        notes = str(outcome.data.get('discovery_notes') or '').strip()
        model_used = chosen

    now = storage.now_iso()

    def _save(curr: VideoProjectOut) -> VideoProjectOut:
        merged = _merge_preserving_existing_sheets(
            profiles, curr.characters.characters
        )
        next_board = CharacterSheetBoardState(
            discovery_notes=notes,
            discovery_model=model_used,
            discovered_at=now,
            characters=merged,
        )
        return curr.model_copy(
            update={'characters': next_board, 'last_error': None}
        )

    return await asyncio.to_thread(
        storage.update_project_sync, project_id, _save
    )
