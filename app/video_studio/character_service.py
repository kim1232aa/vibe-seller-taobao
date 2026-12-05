"""7 character asset fragments & 9:16 character-sheet CRUD/auto-complete."""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
from typing import Any

import httpx

from app.main_3_4.creative_prompts import load_image_prompt
from app.video_studio import VideoStudioError, storage
from app.video_studio.image_gateway_helper import (
    GenerateImageFn,
    generate_studio_image,
)
from app.video_studio.safe_paths import (
    sanitize_asset_id,
    validate_and_decode_image_bytes,
    validate_safe_local_image_path,
)
from app.video_studio.schemas import VideoProjectOut
from app.video_studio.state_helpers import claim_active, release_active
from app.video_studio.workflow_schemas import (
    AutoCompleteCharacterRequest,
    CharacterGenderLiteral,
    CharacterProfile,
    SaveCharactersRequest,
)

MAX_CHARACTERS = 4
_PROMPTS_DIR = Path(__file__).resolve().parents[1] / 'prompts'
_FRAGMENTS_DIR = _PROMPTS_DIR / 'character_assets'

_ETHNICITY_FILES: dict[str, tuple[str, str]] = {
    'asian': ('亚洲裔', 'ethnicity_asian.md'),
    'european': ('欧洲裔', 'ethnicity_european.md'),
    'american': ('美洲裔', 'ethnicity_american.md'),
    'african': ('非裔', 'ethnicity_african.md'),
    'latino': ('拉美裔', 'ethnicity_latino.md'),
}
_GENDER_FILES: dict[str, tuple[str, str]] = {
    'female': ('女性', 'gender_female.md'),
    'male': ('男性', 'gender_male.md'),
}


def load_character_fragments_sync() -> dict[str, Any]:
    """Load 5 ethnicity + 2 gender fragments & asset-sheet prompt metadata."""
    ethnicities = []
    for key, (label, filename) in _ETHNICITY_FILES.items():
        fpath = _FRAGMENTS_DIR / filename
        text = (
            fpath.read_text(encoding='utf-8').strip() if fpath.is_file() else ''
        )
        ethnicities.append({'id': key, 'label': label, 'prompt': text})

    genders = []
    for key, (label, filename) in _GENDER_FILES.items():
        fpath = _FRAGMENTS_DIR / filename
        text = (
            fpath.read_text(encoding='utf-8').strip() if fpath.is_file() else ''
        )
        genders.append({'id': key, 'label': label, 'prompt': text})

    sheet_prompt = load_image_prompt('character_asset_sheet')
    return {
        'ethnicities': ethnicities,
        'genders': genders,
        'sheet_template_preview': sheet_prompt[:400],
        'total_fragments': len(ethnicities) + len(genders),
    }


def _read_fragment(kind: str, key: str) -> str:
    table = _ETHNICITY_FILES if kind == 'ethnicity' else _GENDER_FILES
    entry = table.get(key)
    if entry is None:
        return ''
    fpath = _FRAGMENTS_DIR / entry[1]
    return fpath.read_text(encoding='utf-8').strip() if fpath.is_file() else ''


def build_character_sheet_prompt(profile: CharacterProfile) -> str:
    """Combine character_asset_sheet.md + gender/ethnicity fragments + profile."""
    base_sheet = load_image_prompt('character_asset_sheet')
    gender_frag = _read_fragment('gender', profile.gender)
    eth_frag = _read_fragment('ethnicity', profile.ethnicity)
    gender_label = _GENDER_FILES.get(profile.gender, ('成年人', ''))[0]
    eth_label = _ETHNICITY_FILES.get(profile.ethnicity, ('通用', ''))[0]
    desc = (profile.description or '').strip() or (
        f'虚拟合成{eth_label}{gender_label}电商展示角色，'
        '穿着日常简约家居/通勤服饰，体态自然。'
    )
    parts = [
        base_sheet,
        '【角色身份设定（仅虚拟合成成年角色，严禁映射真实名人）】\n'
        f'- 角色名称：{profile.name}\n'
        f'- 定位与年龄：{profile.role_type} · {profile.age_range}\n'
        f'- 性别与族裔：{gender_label} · {eth_label}\n'
        f'- 角色外观与服饰要求：{desc}',
    ]
    if gender_frag:
        parts.append(gender_frag)
    if eth_frag:
        parts.append(eth_frag)
    return '\n\n'.join(parts).strip()


async def save_characters(
    project_id: str, req: SaveCharactersRequest
) -> VideoProjectOut:
    """Persist user-edited character list (max 4 characters)."""
    if len(req.characters) > MAX_CHARACTERS:
        raise VideoStudioError(
            'CHARACTER_LIMIT_EXCEEDED',
            f'角色资料板最多支持 {MAX_CHARACTERS} 名角色',
            status_code=400,
        )
    now = storage.now_iso()

    def _mutate(curr: VideoProjectOut) -> VideoProjectOut:
        by_id = {c.char_id: c for c in curr.characters.characters}
        cleaned: list[CharacterProfile] = []
        seen_ids: set[str] = set()
        for idx, item in enumerate(req.characters, start=1):
            cid = sanitize_asset_id(item.char_id or f'char_{idx}')
            if cid in seen_ids:
                cid = f'char_{idx}'
            seen_ids.add(cid)
            prev = by_id.get(cid)
            base_prof = item.model_copy(
                update={
                    'char_id': cid,
                    'sheet_rel_path': (
                        item.sheet_rel_path
                        if item.sheet_rel_path is not None
                        else (prev.sheet_rel_path if prev else None)
                    ),
                    'source_origin': (
                        item.source_origin
                        if item.source_origin != 'none'
                        else (prev.source_origin if prev else 'none')
                    ),
                    'width': item.width or (prev.width if prev else 0),
                    'height': item.height or (prev.height if prev else 0),
                    'size_bytes': item.size_bytes
                    or (prev.size_bytes if prev else 0),
                    'model_used': item.model_used
                    or (prev.model_used if prev else None),
                    'updated_at': now,
                }
            )
            prompt_preview = (
                item.prompt_preview.strip()
                or build_character_sheet_prompt(base_prof)
            )
            cleaned.append(
                base_prof.model_copy(update={'prompt_preview': prompt_preview})
            )
        next_board = curr.characters.model_copy(
            update={
                'discovery_notes': req.discovery_notes.strip(),
                'characters': cleaned,
            }
        )
        return curr.model_copy(
            update={'characters': next_board, 'last_error': None}
        )

    return await asyncio.to_thread(
        storage.update_project_sync, project_id, _mutate
    )


def _store_character_sheet_sync(
    project_id: str,
    char_id: str,
    *,
    raw_bytes: bytes,
    width: int,
    height: int,
    ext: str,
    source_origin: str,
    model_used: str | None = None,
    prompt_preview: str | None = None,
) -> VideoProjectOut:
    clean_cid = sanitize_asset_id(char_id)
    rel_path = f'characters/{clean_cid}_sheet.{ext}'
    dest = storage.project_dir(project_id) / rel_path
    storage.write_bytes_atomic_sync(dest, raw_bytes)
    now = storage.now_iso()

    def _mutate(curr: VideoProjectOut) -> VideoProjectOut:
        chars = list(curr.characters.characters)
        idx = next(
            (i for i, c in enumerate(chars) if c.char_id == clean_cid), -1
        )
        if idx == -1:
            if len(chars) >= MAX_CHARACTERS:
                raise VideoStudioError(
                    'CHARACTER_LIMIT_EXCEEDED',
                    f'角色资料板最多支持 {MAX_CHARACTERS} 名角色',
                    status_code=400,
                )
            num_m = re.search(r'(\d+)$', clean_cid)
            label_num = num_m.group(1) if num_m else str(len(chars) + 1)
            prof = CharacterProfile(
                char_id=clean_cid,
                name=f'角色{label_num}·授权参考',
                updated_at=now,
            )
            prof = prof.model_copy(
                update={'prompt_preview': build_character_sheet_prompt(prof)}
            )
            chars.append(prof)
            idx = len(chars) - 1
        target = chars[idx]
        chars[idx] = target.model_copy(
            update={
                'source_origin': source_origin,
                'sheet_rel_path': rel_path,
                'model_used': model_used,
                'width': width,
                'height': height,
                'size_bytes': len(raw_bytes),
                'prompt_preview': prompt_preview or target.prompt_preview,
                'updated_at': now,
            }
        )
        next_board = curr.characters.model_copy(update={'characters': chars})
        return curr.model_copy(
            update={'characters': next_board, 'last_error': None}
        )

    return storage.update_project_sync(project_id, _mutate)


async def upload_character_sheet(
    project_id: str, char_id: str, filename: str | None, raw_bytes: bytes
) -> VideoProjectOut:
    await asyncio.to_thread(storage.get_project_sync, project_id)

    def _work() -> VideoProjectOut:
        w, h, ext = validate_and_decode_image_bytes(
            raw_bytes, filename=filename
        )
        return _store_character_sheet_sync(
            project_id,
            char_id,
            raw_bytes=raw_bytes,
            width=w,
            height=h,
            ext=ext,
            source_origin='own_upload',
        )

    return await asyncio.to_thread(_work)


async def import_local_character_sheet(
    project_id: str, char_id: str, raw_path: str
) -> VideoProjectOut:
    await asyncio.to_thread(storage.get_project_sync, project_id)

    def _work() -> VideoProjectOut:
        safe = validate_safe_local_image_path(raw_path)
        raw = safe.read_bytes()
        w, h, ext = validate_and_decode_image_bytes(raw, filename=safe.name)
        return _store_character_sheet_sync(
            project_id,
            char_id,
            raw_bytes=raw,
            width=w,
            height=h,
            ext=ext,
            source_origin='own_local',
        )

    return await asyncio.to_thread(_work)


async def auto_complete_character_sheet(
    project_id: str,
    char_id: str,
    req: AutoCompleteCharacterRequest,
    *,
    client: httpx.AsyncClient | None = None,
    generate_fn: GenerateImageFn | None = None,
) -> VideoProjectOut:
    """Generate a synthetic 9:16 3-row character asset sheet via gateway."""
    clean_cid = sanitize_asset_id(char_id)
    proj = await asyncio.to_thread(storage.get_project_sync, project_id)
    existing = next(
        (c for c in proj.characters.characters if c.char_id == clean_cid), None
    )
    base_prof = existing or CharacterProfile(
        char_id=clean_cid,
        name=f'合成角色 ({clean_cid})',
    )
    if (
        req.gender is not None
        or req.ethnicity is not None
        or req.description is not None
    ):
        base_prof = base_prof.model_copy(
            update={
                'gender': req.gender or base_prof.gender,
                'ethnicity': req.ethnicity or base_prof.ethnicity,
                'description': (
                    req.description
                    if req.description is not None
                    else base_prof.description
                ),
            }
        )
    prompt = (
        req.custom_prompt.strip()
        if req.custom_prompt and req.custom_prompt.strip()
        else build_character_sheet_prompt(base_prof)
    )
    ref_paths: list[Path] = []
    if (
        existing
        and existing.sheet_rel_path
        and existing.source_origin
        in (
            'own_upload',
            'own_local',
        )
    ):
        try:
            ref_paths.append(
                await asyncio.to_thread(
                    storage.resolve_project_file_sync,
                    project_id,
                    existing.sheet_rel_path,
                )
            )
        except VideoStudioError:
            pass

    claim_active(project_id)
    try:
        pdir = await asyncio.to_thread(storage.project_dir, project_id)
        raw_bytes, w, h, ext, model_used = await generate_studio_image(
            prompt=prompt,
            aspect_ratio='9:16',
            reference_paths=ref_paths,
            staging_parent=pdir / 'characters',
            requested_model=req.model,
            client=client,
            generate_fn=generate_fn,
        )

        def _save_all() -> VideoProjectOut:
            if (
                existing is None
                or req.gender
                or req.ethnicity
                or req.description
            ):

                def _upsert(curr: VideoProjectOut) -> VideoProjectOut:
                    chars = list(curr.characters.characters)
                    pos = next(
                        (
                            i
                            for i, c in enumerate(chars)
                            if c.char_id == clean_cid
                        ),
                        -1,
                    )
                    if pos == -1:
                        if len(chars) >= MAX_CHARACTERS:
                            raise VideoStudioError(
                                'CHARACTER_LIMIT_EXCEEDED',
                                f'角色资料板最多支持 {MAX_CHARACTERS} 名角色',
                                status_code=400,
                            )
                        chars.append(base_prof)
                    else:
                        chars[pos] = base_prof
                    return curr.model_copy(
                        update={
                            'characters': curr.characters.model_copy(
                                update={'characters': chars}
                            )
                        }
                    )

                storage.update_project_sync(project_id, _upsert)
            return _store_character_sheet_sync(
                project_id,
                clean_cid,
                raw_bytes=raw_bytes,
                width=w,
                height=h,
                ext=ext,
                source_origin='synthetic_ai',
                model_used=model_used,
                prompt_preview=prompt,
            )

        return await asyncio.to_thread(_save_all)
    finally:
        release_active(project_id)


def delete_character_sync(project_id: str, char_id: str) -> VideoProjectOut:
    clean_cid = sanitize_asset_id(char_id)

    def _mutate(curr: VideoProjectOut) -> VideoProjectOut:
        target = next(
            (c for c in curr.characters.characters if c.char_id == clean_cid),
            None,
        )
        if target is None:
            raise VideoStudioError(
                'CHARACTER_NOT_FOUND', '未找到指定角色资料', status_code=404
            )
        if target.sheet_rel_path:
            fpath = (
                storage.project_dir(project_id) / target.sheet_rel_path
            ).resolve()
            proot = storage.project_dir(project_id).resolve()
            if fpath.is_relative_to(proot) and fpath.is_file():
                fpath.unlink(missing_ok=True)
        remaining = [
            c for c in curr.characters.characters if c.char_id != clean_cid
        ]
        return curr.model_copy(
            update={
                'characters': curr.characters.model_copy(
                    update={'characters': remaining}
                )
            }
        )

    return storage.update_project_sync(project_id, _mutate)


def resolve_character_image_sync(project_id: str, char_id: str) -> Path:
    clean_cid = sanitize_asset_id(char_id)
    proj = storage.get_project_sync(project_id)
    target = next(
        (c for c in proj.characters.characters if c.char_id == clean_cid), None
    )
    if target is None or not target.sheet_rel_path:
        raise VideoStudioError(
            'CHARACTER_SHEET_NOT_FOUND',
            '该角色尚未上传或生成资料板图片',
            status_code=404,
        )
    return storage.resolve_project_file_sync(project_id, target.sheet_rel_path)


def import_batch_character_slots_sync(
    project_id: str,
    *,
    female_files: list[tuple[Path, str]],
    male_files: list[tuple[Path, str]],
) -> int:
    """Import up to 2 female + 2 male authorized character refs for a batch project."""
    slots: list[tuple[str, str, CharacterGenderLiteral, Path, str]] = []
    for idx, (src, orig) in enumerate(female_files[:2], start=1):
        slots.append((
            f'char_{idx}',
            f'女性角色{idx}·授权参考',
            'female',
            src,
            orig,
        ))
    base_m = len(slots)
    for idx, (src, orig) in enumerate(male_files[:2], start=1):
        slots.append((
            f'char_{base_m + idx}',
            f'男性角色{idx}·授权参考',
            'male',
            src,
            orig,
        ))
    if not slots:
        return 0
    now = storage.now_iso()
    for cid, name, gender, src, orig in slots:
        raw = src.read_bytes()
        w, h, ext = validate_and_decode_image_bytes(
            raw, filename=orig or src.name
        )
        _store_character_sheet_sync(
            project_id,
            cid,
            raw_bytes=raw,
            width=w,
            height=h,
            ext=ext,
            source_origin='own_upload',
        )
        desc_text = f'批量任务授权角色参考 ({orig or src.name})'

        def _tag(
            curr: VideoProjectOut,
            cid_=cid,
            name_=name,
            g_=gender,
            d_=desc_text,
        ) -> VideoProjectOut:
            chars = []
            for ch in curr.characters.characters:
                if ch.char_id == cid_:
                    updated = ch.model_copy(
                        update={
                            'name': name_,
                            'gender': g_,
                            'ethnicity': 'asian',
                            'description': d_,
                            'updated_at': now,
                        }
                    )
                    updated = updated.model_copy(
                        update={
                            'prompt_preview': build_character_sheet_prompt(
                                updated
                            )
                        }
                    )
                    chars.append(updated)
                else:
                    chars.append(ch)
            return curr.model_copy(
                update={
                    'characters': curr.characters.model_copy(
                        update={'characters': chars}
                    )
                }
            )

        storage.update_project_sync(project_id, _tag)
    return len(slots)
