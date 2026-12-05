from __future__ import annotations

import json
from pathlib import Path

from fastapi import HTTPException

from app.free_studio.storage import FreeStudioStorage
from app.image_library.paths import (
    LibraryPaths,
    contained_path,
    resolve_image_path,
    safe_segment,
)
from app.image_library.records import ImageRecord, set_limitations


def free_studio_root(paths: LibraryPaths) -> Path:
    return paths.free_studio or paths.home / 'free_studio'


def free_studio_records(paths: LibraryPaths) -> list[ImageRecord]:
    root = free_studio_root(paths)
    state_file = root / 'state.json'
    if not state_file.exists():
        return []
    state_file = contained_path(str(state_file), (root,))
    try:
        state = json.loads(state_file.read_text(encoding='utf-8'))
        if not isinstance(state, dict) or not isinstance(
            state.get('sessions'), dict
        ):
            raise ValueError('sessions must be an object')
        assets = FreeStudioStorage(root).list_library_assets_sync()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(
            503, '自由生图索引无法读取，请检查 state.json'
        ) from exc
    records: list[ImageRecord] = []
    for asset in assets:
        session_id = str(asset.get('session_id') or '')
        turn_id = str(asset.get('turn_id') or '')
        candidate_id = str(asset.get('candidate_id') or '')
        if not all(
            safe_segment(value)
            for value in (
                session_id,
                turn_id,
                candidate_id,
            )
        ):
            continue
        prompt = str(asset.get('effective_prompt') or asset.get('prompt') or '')
        custom = str(asset.get('prompt') or '')
        record = ImageRecord(
            id=f'free_studio:{candidate_id}',
            source='free_studio',
            candidate_id=candidate_id,
            image_path=str(asset.get('image_path') or ''),
            created_at=str(asset.get('created_at') or ''),
            title=str(asset.get('title') or ''),
            session_id=session_id,
            turn_id=turn_id,
            model=str(asset.get('model') or ''),
            prompt=prompt,
            custom_prompt=custom,
            prompt_origin='recorded' if prompt else 'missing',
            time_origin='turn_created_at',
            generation_method=str(asset.get('mode') or 'generate'),
            generation_note=json.dumps(
                {
                    'mode': asset.get('mode'),
                    'output_size': asset.get('output_size'),
                    'session_id': session_id,
                    'turn_id': turn_id,
                },
                ensure_ascii=False,
            ),
            target_aspect=str(asset.get('target_aspect') or ''),
            reference_images=[
                value
                for value in asset.get('reference_images') or []
                if isinstance(value, str) and value
            ],
            width=int(asset.get('width') or 0),
            height=int(asset.get('height') or 0),
            size_bytes=int(asset.get('size_bytes') or 0),
        )
        try:
            resolve_image_path(record, paths)
        except HTTPException:
            continue
        set_limitations(record)
        records.append(record)
    return records
